"""End-to-end tests for paper-correction impact analysis and the sign-off gate."""

import json
import os
import subprocess
import sys
from hashlib import sha256
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from claimtether.correction import (
    BASIS_CHANGED,
    MANUAL_LOCATION,
    MOVED,
    UNCHANGED,
    CorrectionNotice,
    build_impact_report,
    load_corrections,
    match_citation,
)
from claimtether.corpus import Corpus
from claimtether.discovery import LocalAdapter
from claimtether.publication import export_review, verify_citation
from claimtether.review import Conflict, Workspace
from claimtether.web import handler_for

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "studies.json"
CORRECTED = ROOT / "fixtures" / "correction" / "studies_corrected.json"
NOTICES_FILE = ROOT / "fixtures" / "correction" / "corrections.json"

SOURCE = "成人步道的遮阴使午间路表至少降温 2°C。学校步道的遮阴使午间路表至少降温 2°C。"
ADULT_SCOPE = {"population": "adult", "intervention": "canopy", "comparator": "open",
               "outcome": "surface-cooling", "method": "paired-field", "unit": "c", "threshold": "2"}
SCHOOL_SCOPE = {**ADULT_SCOPE, "population": "school"}


def post_json(root, path, data):
    req = Request(root + path, json.dumps(data).encode(),
                  {"Content-Type": "application/json"})
    with urlopen(req, timeout=5) as response:
        return json.load(response)


def get_json(root, path):
    with urlopen(root + path, timeout=5) as response:
        return json.load(response)


class CorrectionImpactTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "review.sqlite3"
        self.corpus = Corpus.load(FIXTURE)
        self.ws = Workspace(self.db, self.corpus, LocalAdapter())
        self.corrected = Corpus.load(CORRECTED)
        self.notices = load_corrections(NOTICES_FILE)
        self.corrected_payload = json.loads(CORRECTED.read_text(encoding="utf-8"))

    def seed_two_reviews(self, ws=None, *, register_before_school=False):
        """Create the two baseline reviews (adult refuted on 0.8, school supported on 3.1)."""
        ws = ws or self.ws
        doc = ws.create(SOURCE)
        mid = doc["id"]

        doc = ws.configure(mid, "c1", doc["revision"], ADULT_SCOPE)
        doc = ws.check(mid, "c1", doc["revision"], {})
        adult_run = doc["claims"][0]["run"]
        self.assertEqual("refuted", adult_run["recommendation"])
        adult_saved = ws.decide(mid, "c1", doc["revision"], {
            "run_id": adult_run["id"], "verdict": "refuted",
            "reason": "刊行版成人效应 0.8°C 低于 2°C 阈值，构成反证",
            "citations": ["stonewalk/journal/adult"],
        })
        adult_rid = adult_saved["review_id"]
        doc = adult_saved["manuscript"]

        if register_before_school:
            ws.register_correction(self.notices[0], studies=self.corrected_payload)

        doc = ws.configure(mid, "c2", doc["revision"], SCHOOL_SCOPE)
        doc = ws.check(mid, "c2", doc["revision"], {})
        school_run = doc["claims"][1]["run"]
        self.assertEqual("supported", school_run["recommendation"])
        school_saved = ws.decide(mid, "c2", doc["revision"], {
            "run_id": school_run["id"], "verdict": "supported",
            "reason": "学校亚组 3.1°C 达到 2°C 阈值",
            "citations": ["stonewalk/journal/school"],
        })
        school_rid = school_saved["review_id"]
        return mid, adult_rid, school_rid, school_saved["manuscript"], adult_run["id"]

    def test_report_links_corrected_row_to_original_citations(self):
        _, adult_rid, school_rid, _, _ = self.seed_two_reviews()
        report = build_impact_report(
            self.ws.list_reviews(),
            contexts=[(notice, self.corrected) for notice in self.notices],
        )

        self.assertEqual("claimtether.impact.v1", report["format"])
        items = {item["review_id"]: item for item in report["items"]}
        self.assertEqual({adult_rid, school_rid}, set(items))

        adult = items[adult_rid]
        # Clause 1: corrected row + rewritten effect point at the exact old citation.
        self.assertEqual(BASIS_CHANGED, adult["disposition"])
        self.assertTrue(adult["requires_recheck"])
        self.assertFalse(adult["still_valid_as_basis"])
        original = adult["original_citation"]
        self.assertEqual("stonewalk/journal/adult", original["key"])
        self.assertEqual("stonewalk", original["study"])
        self.assertEqual("journal", original["edition"])
        self.assertEqual(5, original["start"])
        self.assertEqual(30, original["end"])
        self.assertEqual("复核探头后，成人步道的午间路表降温为 0.8°C。", original["quote"])
        self.assertEqual("0.8", original["effect"])
        self.assertTrue(verify_citation(original))
        self.assertEqual("stonewalk-journal-adult-row-corr-1", adult["correction"]["id"])
        self.assertEqual("adult", adult["correction"]["row"])
        self.assertEqual("0.8", adult["correction"]["old_effect"])
        self.assertEqual("2.1", adult["correction"]["new_effect"])
        self.assertEqual({"old_effect": "0.8", "new_effect": "2.1",
                         "old_unit": "c", "new_unit": "c", "changed": True},
                        adult["effect_change"])
        # The rewrite flips the threshold verdict basis for the 2°C claim.
        self.assertEqual("refute", adult["original_relation"])
        self.assertEqual("support", adult["new_relation"])
        self.assertEqual("stonewalk/journal/adult", adult["reanchored"]["key"])
        self.assertEqual(10, adult["reanchored"]["start"])
        self.assertEqual(42, adult["reanchored"]["end"])
        self.assertEqual(adult["review_export_url"], f"/api/reviews/{adult_rid}/export")

        # Clause 2: same quote, relocated span, unchanged meaning -> still valid.
        school = items[school_rid]
        self.assertEqual(MOVED, school["disposition"])
        self.assertTrue(school["still_valid_as_basis"])
        self.assertFalse(school["requires_recheck"])
        old_school = school["original_citation"]
        self.assertEqual("stonewalk/journal/school", old_school["key"])
        self.assertEqual((5, 24), (old_school["start"], old_school["end"]))
        self.assertEqual(old_school["quote"], school["reanchored"]["quote"])
        self.assertEqual((19, 38), (school["reanchored"]["start"], school["reanchored"]["end"]))
        self.assertEqual("support", school["new_relation"])

        summary = report["summary"]
        self.assertEqual(2, summary["items_total"])
        self.assertEqual(1, summary["disposition_counts"][BASIS_CHANGED])
        self.assertEqual(1, summary["disposition_counts"][MOVED])
        self.assertEqual(1, summary["still_valid_citations"])
        self.assertEqual([adult_rid], [r["review_id"] for r in summary["affected_reviews"]])
        self.assertEqual(["c1"], [c["claim_key"] for c in summary["claims_to_recheck"]])
        self.assertIn(adult_rid, summary["claims_to_recheck"][0]["review_ids"])
        # Alias lists carry the same impact list.
        self.assertIs(report["impact_list"], report["items"])

    def test_citations_to_untouched_papers_are_out_of_scope(self):
        doc = self.ws.create("广场中年访客路径的午间路表降温至少 1°C。")
        scope = {"population": "plaza", "intervention": "canopy", "comparator": "open",
                 "outcome": "surface-cooling", "method": "paired-field", "unit": "c", "threshold": "1"}
        doc = self.ws.configure(doc["id"], "c1", doc["revision"], scope)
        doc = self.ws.check(doc["id"], "c1", doc["revision"], {})
        run = doc["claims"][0]["run"]
        self.assertEqual("supported", run["recommendation"])
        saved = self.ws.decide(doc["id"], "c1", doc["revision"], {
            "run_id": run["id"], "verdict": "supported", "reason": "北庭广场 1.3°C",
            "citations": ["northcourt/journal/plaza"],
        })
        report = build_impact_report(
            self.ws.list_reviews(),
            contexts=[(notice, self.corrected) for notice in self.notices],
        )
        self.assertEqual([], report["items"])
        self.assertEqual([], report["summary"]["claims_to_recheck"])
        # But the review itself remains exportable.
        exported = export_review(self.ws, saved["review_id"])
        self.assertEqual("northcourt/journal/plaza",
                         exported["selected"][0]["citation"]["key"])

    def test_manual_location_for_ambiguous_and_missing_quotes(self):
        quote = "相同的效应句。"
        passage_one = "结果摘录。" + quote + " 各组测点由附录定义。"
        passage_two = "另一节摘录开头。" + quote + " 后续说明。"
        payload = {"studies": [{
            "id": "s", "editions": [{
                "id": "j", "issued": "2026-01-01", "title": "t",
                "observations": [
                    {"id": "row1", "population": "adult", "quote": quote, "effect": "3.1",
                     "passage": passage_one, "start": 5, "end": 5 + len(quote), "tags": [],
                     "intervention": "canopy", "comparator": "open",
                     "outcome": "surface-cooling", "method": "paired-field", "unit": "c"},
                    {"id": "row2", "population": "school", "quote": quote, "effect": "3.1",
                     "passage": passage_two, "start": len("另一节摘录开头。"),
                     "end": len("另一节摘录开头。") + len(quote), "tags": [],
                     "intervention": "canopy", "comparator": "open",
                     "outcome": "surface-cooling", "method": "paired-field", "unit": "c"},
                ],
            }],
        }]}
        corpus = Corpus(payload["studies"])
        notice = CorrectionNotice(study="s", edition="j", row="corrected-row", new_effect="9.9")
        citation = {
            "key": "s/j/row1", "study": "s", "edition": "j",
            "start": 5, "end": 5 + len(quote), "quote": quote, "passage": passage_one,
            "passage_sha256": sha256(passage_one.encode("utf-8")).hexdigest(),
            "effect": "3.1", "unit": "c",
        }
        ambiguous = match_citation(citation, notice, corpus)
        self.assertEqual(MANUAL_LOCATION, ambiguous.disposition)
        self.assertEqual("quote_matches_multiple_locations", ambiguous.reason)
        self.assertEqual(2, len(ambiguous.candidates))

        # Quote vanished and the stable row is not the correction target.
        other = Corpus([{"id": "s", "editions": [{"id": "j", "issued": "2026-01-01",
                        "title": "t", "observations": [
                            {"id": "rowX", "population": "adult", "quote": "完全不同的句子。",
                             "effect": "1.0", "passage": "结果摘录。完全不同的句子。",
                             "start": 5, "end": 5 + len("完全不同的句子。"), "tags": [],
                             "intervention": "canopy", "comparator": "open",
                             "outcome": "surface-cooling", "method": "paired-field", "unit": "c"}]}]}])
        missing = match_citation(citation, notice, other)
        self.assertEqual(MANUAL_LOCATION, missing.disposition)
        self.assertEqual("quote_not_found_in_corrected_text", missing.reason)

        # The named corrected row itself is absent from the corrected corpus.
        ghost_notice = CorrectionNotice(study="s", edition="j", row="row1", new_effect="9.9")
        ghost = match_citation(citation, ghost_notice, other)
        self.assertEqual(MANUAL_LOCATION, ghost.disposition)
        self.assertEqual("corrected_row_missing_from_corrected_corpus", ghost.reason)

    def test_gate_blocks_stale_signoff_but_history_stays_exportable(self):
        mid, adult_rid, school_rid, last_doc, adult_run_id = self.seed_two_reviews(
            register_before_school=True)

        # The school review was saved after registration: its citation only moved,
        # so the gate lets it through and it is already in history.
        self.assertEqual(2, len(self.ws.list_reviews()))

        adult_review = self.ws.get_review(adult_rid)
        blocked = self.ws.blocking_citations(adult_review["selected"])
        self.assertEqual(1, len(blocked))
        self.assertEqual("stonewalk/journal/adult", blocked[0]["key"])
        self.assertEqual(BASIS_CHANGED, blocked[0]["disposition"])

        # Trying to re-sign the stale adult run with the old 0.8 citation is refused.
        with self.assertRaises(Conflict) as caught:
            self.ws.decide(mid, "c1", last_doc["revision"], {
                "run_id": adult_run_id, "verdict": "refuted",
                "reason": "试图沿用更正前的旧证据再次签审",
                "citations": ["stonewalk/journal/adult"],
            })
        self.assertIn("更正影响未解除", str(caught.exception))
        # The rejected attempt wrote nothing.
        self.assertEqual(2, len(self.ws.list_reviews()))
        self.assertEqual(last_doc["revision"], self.ws.get(mid)["revision"])

        # Restart against the corrected corpus: issued reviews still export by
        # their original snapshots, and the registry (SQLite) survives reopen.
        reopened = Workspace(self.db, self.corrected, LocalAdapter())
        old_export = export_review(reopened, adult_rid)
        old_citation = old_export["selected"][0]["citation"]
        self.assertEqual("0.8", old_citation["effect"])
        self.assertTrue(verify_citation(old_citation))
        school_export = export_review(reopened, school_rid)
        self.assertTrue(verify_citation(school_export["selected"][0]["citation"]))

        report = reopened.impact_report()
        self.assertEqual({adult_rid, school_rid},
                         {item["review_id"] for item in report["items"]})

        # Remediation loop: re-run retrieval on the corrected corpus, obtain the
        # rewritten 2.1 evidence, and sign the new run — the new citation is
        # unchanged against the corrected text and the gate passes.
        current = reopened.get(mid)
        checked = reopened.check(mid, "c1", current["revision"], {})
        new_run = checked["claims"][0]["run"]
        self.assertEqual("supported", new_run["recommendation"])
        new_adult = next(c for c in new_run["candidates"]
                         if c["key"] == "stonewalk/journal/adult")
        self.assertEqual("support", new_adult["relation"])
        self.assertEqual("2.1", new_adult["citation"]["effect"])
        saved = reopened.decide(mid, "c1", checked["revision"], {
            "run_id": new_run["id"], "verdict": "supported",
            "reason": "按更正后 2.1°C 重新核验，达到 2°C 阈值",
            "citations": ["stonewalk/journal/adult"],
        })
        new_export = export_review(reopened, saved["review_id"])
        self.assertEqual("2.1", new_export["selected"][0]["citation"]["effect"])
        self.assertTrue(verify_citation(new_export["selected"][0]["citation"]))
        # The original issued review remains available unchanged.
        self.assertEqual("0.8",
                         export_review(reopened, adult_rid)["selected"][0]["citation"]["effect"])

    def test_gate_blocks_manual_location_citation(self):
        import copy

        mid, adult_rid, _, last_doc, adult_run_id = self.seed_two_reviews()
        # A "corrected" corpus where the corrected adult row keeps the old effect
        # but its sentence was rewritten so the old quote has no unique anchor.
        payload = copy.deepcopy(json.loads(FIXTURE.read_text(encoding="utf-8")))
        adult = next(r for s in payload["studies"] if s["id"] == "stonewalk"
                     for e in s["editions"] if e["id"] == "journal"
                     for r in e["observations"] if r["id"] == "adult")
        new_quote = "表中该行数据经人工复核后改为另一段表述。"
        adult["quote"] = new_quote
        adult["passage"] = "结果摘录。" + new_quote + " 附录说明。"
        adult["start"] = 5
        adult["end"] = 5 + len(new_quote)
        # effect stays 0.8 so the effect-rewrite branch does not fire; the
        # citation must fall through to text localization and be flagged manual.
        notice = CorrectionNotice(id="manual-case-1", study="stonewalk",
                                  edition="journal", row="adult",
                                  old_effect="0.8", new_effect="0.8")
        self.ws.register_correction(notice, studies=payload)

        adult_review = self.ws.get_review(adult_rid)
        blocked = self.ws.blocking_citations(adult_review["selected"])
        self.assertEqual(1, len(blocked))
        self.assertEqual(MANUAL_LOCATION, blocked[0]["disposition"])

        with self.assertRaises(Conflict) as caught:
            self.ws.decide(mid, "c1", last_doc["revision"], {
                "run_id": adult_run_id, "verdict": "refuted",
                "reason": "引文定位不明仍尝试签审",
                "citations": ["stonewalk/journal/adult"],
            })
        self.assertIn("待人工定位", str(caught.exception))
        self.assertEqual(2, len(self.ws.list_reviews()))

    def test_http_impact_endpoint_registry_and_gate(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(self.ws))
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        root = f"http://127.0.0.1:{server.server_port}"

        doc = post_json(root, "/api/manuscripts", {"source": SOURCE})
        path = f"/api/manuscripts/{doc['id']}/claims/c1"
        doc = post_json(root, path + "/scope", {**ADULT_SCOPE, "revision": doc["revision"]})
        checked = post_json(root, path + "/check", {"pins": {}, "revision": doc["revision"]})
        run_id = checked["claims"][0]["run"]["id"]
        review_resp = post_json(root, path + "/review", {
            "revision": checked["revision"], "run_id": run_id,
            "verdict": "refuted", "reason": "HTTP 端到端种子审阅",
            "citations": ["stonewalk/journal/adult"],
        })
        rid = review_resp["review_id"]
        latest_revision = review_resp["manuscript"]["revision"]

        # Ad-hoc impact package (correction notice + corrected corpus payload).
        report = post_json(root, "/api/impact", {
            "corrections": [self.notices[0].to_dict()],
            "corpus": self.corrected_payload,
        })
        self.assertEqual(BASIS_CHANGED, report["items"][0]["disposition"])
        self.assertEqual("stonewalk/journal/adult",
                         report["items"][0]["original_citation"]["key"])
        self.assertEqual("2.1", report["items"][0]["correction"]["new_effect"])

        # Persist the correction; GET /api/impact now uses the registry.
        record = post_json(root, "/api/corrections", {
            "notice": self.notices[0].to_dict(), "studies": self.corrected_payload})
        self.assertEqual(self.notices[0].id, record["notice"]["id"])
        self.assertEqual(1, len(get_json(root, "/api/corrections")["corrections"]))
        registered_report = get_json(root, "/api/impact")
        self.assertEqual(1, len(registered_report["items"]))
        reviews = get_json(root, "/api/reviews")["reviews"]
        self.assertIn(rid, [item["id"] for item in reviews])

        # The old run can no longer be signed over HTTP -> 409.
        with self.assertRaises(HTTPError) as caught:
            post_json(root, path + "/review", {
                "revision": latest_revision, "run_id": run_id,
                "verdict": "refuted", "reason": "HTTP 旧证据签审",
                "citations": ["stonewalk/journal/adult"],
            })
        self.assertEqual(409, caught.exception.code)
        caught.exception.close()

        # The issued review is still downloadable with its original citation.
        export = get_json(root, f"/api/reviews/{rid}/export")
        self.assertEqual("0.8", export["selected"][0]["citation"]["effect"])

    def test_cli_impact_report(self):
        mid, adult_rid, school_rid, _, _ = self.seed_two_reviews()
        out = Path(self.tmp.name) / "impact.json"
        env = {**os.environ, "PYTHONPATH": str(ROOT)}
        proc = subprocess.run(
            [sys.executable, "-m", "claimtether", "impact",
             "--db", str(self.db), "--corpus", str(CORRECTED),
             "--corrections", str(NOTICES_FILE), "--out", str(out)],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual("claimtether.impact.v1", report["format"])
        by_review = {item["review_id"]: item for item in report["items"]}
        self.assertEqual({adult_rid, school_rid}, set(by_review))
        self.assertEqual(BASIS_CHANGED, by_review[adult_rid]["disposition"])
        self.assertEqual(MOVED, by_review[school_rid]["disposition"])


if __name__ == "__main__":
    unittest.main()
