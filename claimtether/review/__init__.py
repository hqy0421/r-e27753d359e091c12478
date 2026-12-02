"""Transactional review workspace and immutable review history."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from claimtether.assessment import result
from claimtether.correction import (
    BLOCKING,
    CorrectionNotice,
    build_impact_report,
    corpus_from_payload,
    match_citation,
)
from claimtether.discovery import discover
from claimtether.manuscript import grounded_claims, scope_from


class Missing(LookupError):
    pass


class Conflict(RuntimeError):
    pass


class Workspace:
    def __init__(self, path, corpus, adapter, seed_corrections=()):
        self.path = Path(path)
        self.corpus = corpus
        self.adapter = adapter
        #: Correction notices supplied at startup (e.g. --corrections); they
        #: are not persisted but participate in impact analysis and the gate.
        self.seed_corrections = tuple(
            notice if isinstance(notice, CorrectionNotice)
            else CorrectionNotice.from_dict(notice)
            for notice in seed_corrections
        )
        with closing(self.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS manuscripts (
                    id TEXT PRIMARY KEY,
                    revision INTEGER NOT NULL,
                    body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reviews (
                    id TEXT PRIMARY KEY,
                    body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS corrections (
                    id TEXT PRIMARY KEY,
                    body TEXT NOT NULL
                );
            """)

    def connect(self):
        return sqlite3.connect(self.path)

    def create(self, source):
        if not isinstance(source, str) or not source.strip() or len(source) > 12000:
            raise ValueError("enter 1 to 12000 characters")
        claims = grounded_claims(source, self.adapter.decompose(source))
        if not claims:
            raise ValueError("no grounded claims")
        doc = {"id": uuid4().hex, "revision": 0, "source": source, "claims": claims}
        with closing(self.connect()) as db, db:
            db.execute("INSERT INTO manuscripts VALUES (?, ?, ?)", (doc["id"], 0, json.dumps(doc)))
        return doc

    def _record(self, table, key):
        sql = {
            "manuscripts": "SELECT body FROM manuscripts WHERE id=?",
            "reviews": "SELECT body FROM reviews WHERE id=?",
        }[table]
        with closing(self.connect()) as db:
            row = db.execute(sql, (key,)).fetchone()
        if row is None:
            raise Missing(f"unknown {table} id")
        return json.loads(row[0])

    def get(self, key):
        return self._record("manuscripts", key)

    def get_review(self, key):
        return self._record("reviews", key)

    def list_reviews(self):
        """All issued review snapshots, oldest first (review history is immutable)."""
        with closing(self.connect()) as db:
            rows = db.execute("SELECT body FROM reviews ORDER BY rowid").fetchall()
        return [json.loads(row[0]) for row in rows]

    def review_summaries(self):
        summaries = []
        for review in self.list_reviews():
            claim = review.get("claim") or {}
            summaries.append({
                "id": review.get("id"),
                "manuscript_id": review.get("manuscript_id"),
                "claim_key": claim.get("key"),
                "claim_text": claim.get("text"),
                "verdict": review.get("verdict"),
                "reason": review.get("reason"),
                "export_url": f"/api/reviews/{review.get('id')}/export",
            })
        return summaries

    # -- Paper corrections and impact analysis -----------------------------

    def register_correction(self, notice, studies=None):
        """Persist a correction notice, optionally with its corrected corpus payload.

        ``notice`` is a :class:`CorrectionNotice` or a JSON-ready dict.
        ``studies`` is the corrected ``studies.json`` object (or studies list);
        when omitted the workspace's active corpus is used for matching.  The
        payload is validated through :class:`Corpus` so bad anchors fail fast.
        """
        parsed = notice if isinstance(notice, CorrectionNotice) else CorrectionNotice.from_dict(notice)
        studies_payload = None
        if studies is not None:
            studies_payload = studies if isinstance(studies, dict) else json.loads(studies)
            corpus_from_payload(studies_payload)  # validates every span
        record = {"notice": parsed.to_dict(), "studies": studies_payload}
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO corrections VALUES (?, ?)",
                       (parsed.id, json.dumps(record, ensure_ascii=False)))
        return record

    def list_corrections(self):
        records = [{"notice": notice.to_dict(), "studies": None, "source": "startup"}
                   for notice in self.seed_corrections]
        with closing(self.connect()) as db:
            rows = db.execute("SELECT body FROM corrections ORDER BY rowid").fetchall()
        for row in rows:
            record = json.loads(row[0])
            record["source"] = "registered"
            records.append(record)
        return records

    def _correction_contexts(self, correction_id=None):
        """Return ``(notice, corrected_corpus)`` pairs, DB records overriding seeds."""
        by_id: dict[str, tuple[CorrectionNotice, object]] = {}
        for notice in self.seed_corrections:
            by_id[notice.id] = (notice, self.corpus)
        with closing(self.connect()) as db:
            rows = db.execute("SELECT body FROM corrections ORDER BY rowid").fetchall()
        for row in rows:
            record = json.loads(row[0])
            notice = CorrectionNotice.from_dict(record["notice"])
            corpus = (corpus_from_payload(record["studies"])
                      if record.get("studies") is not None else self.corpus)
            by_id[notice.id] = (notice, corpus)
        contexts = list(by_id.values())
        if correction_id is not None:
            contexts = [(notice, corpus) for notice, corpus in contexts
                        if notice.id == correction_id]
        return contexts

    def impact_report(self, correction_id=None, *, notices=None, corpus=None):
        """Build the correction impact list over every issued review.

        With no arguments the registered/startup corrections are used.  For
        ad-hoc analysis pass ``notices`` (and optionally the corrected
        ``corpus``); otherwise each notice's stored payload or the workspace
        corpus is used.
        """
        reviews = self.list_reviews()
        if notices is not None:
            resolved_corpus = corpus or self.corpus
            contexts = [(notice if isinstance(notice, CorrectionNotice)
                         else CorrectionNotice.from_dict(notice), resolved_corpus)
                        for notice in notices]
        else:
            contexts = self._correction_contexts(correction_id)
        return build_impact_report(reviews, contexts=contexts)

    # Descriptive aliases.
    correction_impact = impact_report
    analyze_impact = impact_report

    def blocking_citations(self, selected):
        """Assess selected review candidates against registered corrections.

        Returns a list of blocking assessments (basis changed or awaiting
        manual location).  Citations in papers with no registered correction
        are not assessed and therefore remain signable.
        """
        blocked = []
        contexts = self._correction_contexts()
        if not contexts:
            return blocked
        for item in selected:
            citation = item.get("citation") if isinstance(item, dict) else None
            if not isinstance(citation, dict):
                continue
            for notice, corrected_corpus in contexts:
                if citation.get("study") != notice.study or citation.get("edition") != notice.edition:
                    continue
                match = match_citation(citation, notice, corrected_corpus)
                if match.disposition in BLOCKING:
                    blocked.append({
                        "key": citation.get("key"),
                        "correction_id": notice.id,
                        "correction_row": notice.row,
                        "disposition": match.disposition,
                        "disposition_label": match.to_dict()["disposition_label"],
                        "reason": match.reason,
                        "effect_change": match.effect_change,
                    })
                    break
        return blocked

    def _claim_at(self, key, claim_key, expected):
        if type(expected) is not int or expected < 0:
            raise ValueError("revision must be a nonnegative integer")
        doc = self.get(key)
        if doc["revision"] != expected:
            raise Conflict("manuscript revision has changed")
        for claim in doc["claims"]:
            if claim["key"] == claim_key:
                return doc, claim
        raise Missing("unknown claim")

    def _save(self, doc, review=None):
        previous = doc["revision"]
        doc["revision"] += 1
        with closing(self.connect()) as db, db:
            changed = db.execute("UPDATE manuscripts SET revision=?, body=? WHERE id=? AND revision=?",
                                 (doc["revision"], json.dumps(doc), doc["id"], previous))
            if changed.rowcount != 1:
                raise Conflict("manuscript revision has changed")
            if review is not None:
                db.execute("INSERT INTO reviews VALUES (?, ?)", (review["id"], json.dumps(review)))
        return doc

    def configure(self, key, claim_key, expected, data):
        doc, claim = self._claim_at(key, claim_key, expected)
        scope = scope_from(data)
        if claim["scope"] != scope:
            claim["scope"] = scope
            claim.pop("run", None)
            claim.pop("review_id", None)
            return self._save(doc)
        return doc

    def check(self, key, claim_key, expected, pins):
        doc, claim = self._claim_at(key, claim_key, expected)
        if claim["scope"] is None:
            raise ValueError("configure claim scope first")
        if not isinstance(pins, dict) or any(not isinstance(v, str) for v in pins.values()):
            raise ValueError("pins must map study ids to edition ids")
        editions, observations, rejected = discover(claim, self.corpus, pins, self.adapter)
        run = result(claim["scope"], observations, rejected)
        claim["run"] = {"id": uuid4().hex, "editions": editions, **run}
        claim.pop("review_id", None)
        return self._save(doc)

    def decide(self, key, claim_key, expected, data):
        doc, claim = self._claim_at(key, claim_key, expected)
        run = claim.get("run")
        if run is None or data.get("run_id") != run["id"]:
            raise Conflict("review requires the current evidence run")
        verdict = data.get("verdict")
        if verdict not in ("supported", "refuted", "conflicting", "unsupported"):
            raise ValueError("unknown verdict")
        reason = data.get("reason")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 3000:
            raise ValueError("enter a review reason up to 3000 characters")
        keys = data.get("citations")
        if not isinstance(keys, list) or any(not isinstance(item, str) for item in keys):
            raise ValueError("citations must be a list of observation keys")
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate citation")
        by_key = {candidate["key"]: candidate for candidate in run["candidates"]}
        if any(item not in by_key for item in keys):
            raise ValueError("citation not present in current evidence run")
        selected = [by_key[item] for item in keys]
        # Correction gate: a citation whose row effect was rewritten or whose
        # correspondence to the corrected text is unresolved cannot support a
        # new sign-off.  Already issued reviews stay untouched and exportable
        # through their stored snapshots.
        blocked = self.blocking_citations(selected)
        if blocked:
            details = "；".join(
                f"{entry['key']}（{entry['disposition_label']}）" for entry in blocked
            )
            raise Conflict(
                "更正影响未解除，旧引文不能用于签审：" + details
                + "。请按更正后原文重新检索、核对效应后再保存审阅"
            )
        present = {item["relation"] for item in selected}
        required = {"supported": {"support"}, "refuted": {"refute"},
                    "conflicting": {"support", "refute"}, "unsupported": set()}[verdict]
        if not required <= present:
            raise ValueError("selected citations do not justify verdict")
        if verdict != "unsupported" and verdict != run["recommendation"]:
            raise ValueError("verdict must account for conflicting or ineligible evidence")
        review = {
            "id": uuid4().hex, "manuscript_id": doc["id"], "source": doc["source"],
            "claim": {field: claim[field] for field in ("key", "start", "end", "text", "scope")},
            "run": run, "verdict": verdict, "reason": reason.strip(), "selected": selected,
        }
        claim["review_id"] = review["id"]
        self._save(doc, review)
        return {"manuscript": doc, "review_id": review["id"]}
