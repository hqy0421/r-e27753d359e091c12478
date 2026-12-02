"""Correction impact analysis: trace a paper correction back to issued reviews.

A paper correction rewrites one table row (its effect value and often the
surrounding sentence).  ClaimTether review records are immutable snapshots that
carry the exact cited quote, character span, passage and SHA-256.  This module
matches every citation selected by an issued review against the corrected
edition and classifies the correspondence:

``unchanged``
    The cited quote is still present at the same span in the corrected text.
``moved``
    The quote text and meaning are unchanged but its position changed (the
    sentence/row was relocated or re-typeset).  The citation remains a valid
    reviewed basis, re-anchored to the new span.
``basis_changed``
    The citation is the corrected table row itself and its effect value was
    rewritten, so the conclusion basis no longer holds.  The old evidence must
    not be used to sign a new review.
``manual_location``
    The citation cannot be uniquely matched to the corrected original text
    (quote missing or several equally plausible locations).  It is flagged for
    manual localization and blocks new sign-off until resolved.

Already issued reviews stay readable through their stored snapshots and the
existing export endpoint; this analysis never mutates review history.
"""

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from typing import Iterable, Sequence
from uuid import uuid4

from claimtether.assessment import canonical, evaluate
from claimtether.corpus import Corpus
from claimtether.manuscript import Span

# Disposition codes (machine-readable; Chinese labels for the workbench).
UNCHANGED = "unchanged"
MOVED = "moved"
BASIS_CHANGED = "basis_changed"
MANUAL_LOCATION = "manual_location"

ALL_STATUSES = (UNCHANGED, MOVED, BASIS_CHANGED, MANUAL_LOCATION)

DISPOSITION_LABELS = {
    UNCHANGED: "原文一致，位置未变",
    MOVED: "仅位置变动，文字与含义未变",
    BASIS_CHANGED: "更正行效应值改写，结论依据改变",
    MANUAL_LOCATION: "无法唯一对应更正后原文，待人工定位",
}

#: Dispositions under which the old citation may still support a review.
STILL_VALID = frozenset({UNCHANGED, MOVED})
#: Dispositions under which signing a new review with the old citation is forbidden.
BLOCKING = frozenset({BASIS_CHANGED, MANUAL_LOCATION})

REPORT_FORMAT = "claimtether.impact.v1"


@dataclass(frozen=True)
class CorrectionNotice:
    """One corrected table row in one study edition.

    ``new_effect`` is the rewritten effect value (the correction itself);
    ``old_effect`` is optional context for the report.  ``unit`` defaults to
    the cited observation's unit when omitted.
    """

    study: str
    edition: str
    row: str
    new_effect: str
    id: str = ""
    old_effect: str | None = None
    unit: str | None = None
    issued: str | None = None
    note: str | None = None

    def __post_init__(self):
        for name in ("study", "edition", "row", "new_effect"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"correction missing {name}")
        if not self.id:
            object.__setattr__(self, "id", uuid4().hex)
        # Effect values are decimal strings in this corpus convention.
        try:
            from decimal import Decimal

            Decimal(self.new_effect)
            if self.old_effect is not None:
                Decimal(self.old_effect)
        except Exception as exc:  # InvalidOperation / ValueError
            raise ValueError("correction effect must be a decimal string") from exc

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict):
            raise ValueError("correction must be a JSON object")

        def pick(*keys):
            for key in keys:
                if key in data and data[key] is not None:
                    return data[key]
            return None

        def effect_value(*keys, nested=()):
            value = pick(*keys)
            if value is not None:
                return value
            for key in nested:
                container = data.get(key)
                if isinstance(container, dict):
                    inner = container.get("effect") or container.get("value") or container.get("effect_value")
                    if inner is not None:
                        return inner
                elif container is not None:
                    return container
            return None

        study = pick("study", "study_id")
        edition = pick("edition", "edition_id")
        row = pick("row", "observation", "observation_id", "row_id", "row_key")
        new_effect = effect_value("new_effect", "newEffect", "corrected_effect",
                                  "effect_after", "new_value", nested=("new", "corrected"))
        old_effect = effect_value("old_effect", "oldEffect", "previous_effect",
                                  "effect_before", "old_value", nested=("old", "previous"))
        missing = [name for name, value in (("study", study), ("edition", edition),
                                            ("row", row), ("new_effect", new_effect))
                   if value is None or (isinstance(value, str) and not value.strip())]
        if missing:
            raise ValueError(f"correction missing {', '.join(missing)}")
        return cls(
            id=str(pick("id", "correction_id") or ""),
            study=str(study),
            edition=str(edition),
            row=str(row),
            new_effect=str(new_effect),
            old_effect=(None if old_effect is None else str(old_effect)),
            unit=(None if pick("unit", "effect_unit") is None else str(pick("unit", "effect_unit"))),
            issued=(None if pick("issued", "issued_at", "date") is None
                    else str(pick("issued", "issued_at", "date"))),
            note=(None if pick("note", "notes", "summary") is None
                  else str(pick("note", "notes", "summary"))),
        )

    def to_dict(self):
        return {
            "id": self.id,
            "study": self.study,
            "edition": self.edition,
            "row": self.row,
            "old_effect": self.old_effect,
            "new_effect": self.new_effect,
            "unit": self.unit,
            "issued": self.issued,
            "note": self.note,
        }


def load_corrections(path) -> list[CorrectionNotice]:
    """Load correction notices from a JSON file.

    Accepts either a bare list of notices or an object with a
    ``corrections`` (or ``notices``) list.
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, list):
        raw = data
    elif isinstance(data, dict):
        raw = data.get("corrections") or data.get("notices")
        if raw is None and isinstance(data.get("correction"), dict):
            raw = [data["correction"]]
        if raw is None:
            # A single notice object.
            raw = [data]
    else:
        raise ValueError("corrections file must be a JSON list or object")
    return [CorrectionNotice.from_dict(item) for item in raw]


def corpus_from_payload(data) -> Corpus:
    """Build a :class:`Corpus` from a posted corpus payload (file object or list)."""
    if isinstance(data, Corpus):
        return data
    if isinstance(data, dict):
        studies = data.get("studies", data)
    else:
        studies = data
    if not isinstance(studies, list):
        raise ValueError("corpus payload must contain a studies list")
    return Corpus(studies)


def parse_citation_key(key: str) -> tuple[str, str, str]:
    parts = str(key).split("/")
    if len(parts) != 3:
        raise ValueError(f"invalid observation key: {key!r}")
    return parts[0], parts[1], parts[2]


def _effect_differs(old_effect, old_unit, new_effect, new_unit) -> bool:
    try:
        old_value, old_dimension = canonical(str(old_effect), old_unit or "c")
        new_value, new_dimension = canonical(str(new_effect), new_unit or "c")
    except Exception:
        return str(old_effect) != str(new_effect) or old_unit != new_unit
    return old_dimension != new_dimension or old_value != new_value


def _anchor_from_occurrence(row, start: int, end: int, quote: str) -> dict:
    passage = row.passage
    span = Span(start, end, quote)
    if not span.verified(passage):
        raise ValueError(f"anchor does not verify for {row.key}")
    anchor = row.citation()
    anchor.update({
        "start": start,
        "end": end,
        "quote": quote,
        "passage": passage,
        "passage_sha256": sha256(passage.encode("utf-8")).hexdigest(),
    })
    return anchor


def find_quote_anchors(quote: str, corpus: Corpus, study: str, edition: str) -> list[dict]:
    """Return every verified occurrence of ``quote`` in the corrected edition.

    Occurrences are returned as citation-shaped anchor dicts, deduplicated by
    ``(observation key, start, end, passage hash)``.
    """
    anchors: list[dict] = []
    seen: set[tuple] = set()
    for row in corpus.observations.values():
        if row.study != study or row.edition != edition:
            continue
        # Every occurrence inside the row's excerpt, including the canonical
        # observation span (which is always verified by Corpus construction).
        cursor = 0
        while True:
            index = row.passage.find(quote, cursor)
            if index < 0:
                break
            end = index + len(quote)
            if 0 <= index < end <= len(row.passage):
                anchor = _anchor_from_occurrence(row, index, end, quote)
                identity = (anchor["key"], anchor["start"], anchor["end"],
                            anchor["passage_sha256"])
                if identity not in seen:
                    seen.add(identity)
                    anchors.append(anchor)
            cursor = index + max(1, len(quote))
    return anchors


@dataclass(frozen=True)
class CitationMatch:
    """Result of mapping one original-review citation onto the corrected text."""

    disposition: str
    reason: str
    original_key: str
    anchor: dict | None = None
    candidates: tuple[dict, ...] = ()
    effect_change: dict | None = None
    new_relation: str | None = None
    new_reasons: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "disposition": self.disposition,
            "disposition_label": DISPOSITION_LABELS[self.disposition],
            "reason": self.reason,
            "original_key": self.original_key,
            "anchor": self.anchor,
            "candidates": list(self.candidates),
            "effect_change": self.effect_change,
            "new_relation": self.new_relation,
            "new_reasons": list(self.new_reasons),
            "still_valid_as_basis": self.disposition in STILL_VALID,
            "requires_recheck": self.disposition in BLOCKING,
        }


def match_citation(citation: dict, notice: CorrectionNotice, corpus: Corpus,
                   scope: dict | None = None) -> CitationMatch:
    """Map one stored review citation to the corrected edition.

    ``scope`` is the claim's structured verification scope (from the review
    snapshot); when provided and the corrected row is available, the new
    support/refute relation is recomputed so the report can show whether the
    verdict basis flipped.
    """
    key = citation.get("key", "")
    old_study, old_edition, old_row = parse_citation_key(key)
    target_key = f"{notice.study}/{notice.edition}/{notice.row}"
    target = corpus.observations.get(target_key)
    is_corrected_row = (old_study == notice.study
                        and old_edition == notice.edition
                        and old_row == notice.row)

    anchors = find_quote_anchors(citation.get("quote", ""), corpus,
                                 notice.study, notice.edition)

    # The corrected row itself: the notice + stable row identity carry the
    # rewritten effect value; this is the clause-1 link to the old citation.
    if is_corrected_row:
        if target is None:
            # The notice names a row that does not exist in the corrected text:
            # the correspondence cannot be anchored to the new original.
            return CitationMatch(
                MANUAL_LOCATION,
                "corrected_row_missing_from_corrected_corpus",
                key,
                effect_change={
                    "old_effect": citation.get("effect"),
                    "new_effect": notice.new_effect,
                    "old_unit": citation.get("unit"),
                    "new_unit": notice.unit or citation.get("unit"),
                    "changed": True,
                },
            )
        new_effect, new_unit = target.effect, target.unit
        anchor = target.citation()
        changed = _effect_differs(citation.get("effect"), citation.get("unit", "c"),
                                  new_effect, new_unit)
        if not changed and notice.new_effect:
            changed = _effect_differs(citation.get("effect"), citation.get("unit", "c"),
                                      notice.new_effect,
                                      notice.unit or citation.get("unit") or "c")
        if changed:
            effect_change = {
                "old_effect": citation.get("effect"),
                "new_effect": new_effect,
                "old_unit": citation.get("unit"),
                "new_unit": new_unit,
                "changed": True,
            }
            new_relation = None
            new_reasons: tuple[str, ...] = ()
            if scope is not None and target is not None:
                evaluation = evaluate(scope, target)
                new_relation = evaluation["relation"]
                new_reasons = tuple(evaluation["reasons"])
            return CitationMatch(
                BASIS_CHANGED,
                "corrected_row_effect_rewritten",
                key,
                anchor=anchor,
                effect_change=effect_change,
                new_relation=new_relation,
                new_reasons=new_reasons,
            )

    # Same-paper citations (and corrected rows whose value did not change):
    # correspondence is established by verbatim quote uniqueness.
    if len(anchors) == 1:
        anchor = anchors[0]
        same_position = (
            anchor["key"] == key
            and anchor["start"] == citation.get("start")
            and anchor["end"] == citation.get("end")
            and anchor.get("passage_sha256") == citation.get("passage_sha256")
        )
        status = UNCHANGED if same_position else MOVED
        reason = ("quote_unchanged_at_same_span" if same_position
                  else "quote_relocated_same_meaning")
        new_relation = None
        new_reasons: tuple[str, ...] = ()
        if scope is not None:
            anchored_row = corpus.observations.get(anchor["key"])
            if anchored_row is not None:
                evaluation = evaluate(scope, anchored_row)
                new_relation = evaluation["relation"]
                new_reasons = tuple(evaluation["reasons"])
        return CitationMatch(status, reason, key, anchor=anchor,
                             new_relation=new_relation, new_reasons=new_reasons)

    if len(anchors) > 1:
        return CitationMatch(
            MANUAL_LOCATION,
            "quote_matches_multiple_locations",
            key,
            candidates=tuple(anchors),
        )

    if is_corrected_row and target is not None:
        return CitationMatch(
            MANUAL_LOCATION,
            "corrected_row_text_not_unique",
            key,
            anchor=target.citation(),
        )
    return CitationMatch(MANUAL_LOCATION, "quote_not_found_in_corrected_text", key)


def _contexts_for_citation(citation: dict,
                            contexts: Sequence[tuple[CorrectionNotice, Corpus]]
                            ) -> tuple[CorrectionNotice, Corpus] | None:
    study = citation.get("study")
    edition = citation.get("edition")
    try:
        key_study, key_edition, key_row = parse_citation_key(citation.get("key", ""))
    except ValueError:
        key_study = key_edition = key_row = None
    study = study or key_study
    edition = edition or key_edition
    scoped = [(notice, corpus) for notice, corpus in contexts
              if notice.study == study and notice.edition == edition]
    if not scoped:
        return None
    for notice, corpus in scoped:
        if notice.row == key_row:
            return notice, corpus
    return scoped[0]


def _build_item(review: dict, selected: dict, citation: dict,
                notice: CorrectionNotice, match: CitationMatch) -> dict:
    claim = review.get("claim") or {}
    run = review.get("run") or {}
    run_candidates = {candidate.get("key"): candidate
                      for candidate in run.get("candidates", []) if isinstance(candidate, dict)}
    run_candidate = run_candidates.get(citation.get("key"), {})
    old_relation = selected.get("relation") or run_candidate.get("relation")
    old_reasons = selected.get("reasons") or run_candidate.get("reasons") or []
    return {
        "id": f"{review.get('id')}:{citation.get('key')}",
        "review_id": review.get("id"),
        "manuscript_id": review.get("manuscript_id"),
        "claim": {
            "key": claim.get("key"),
            "text": claim.get("text"),
            "start": claim.get("start"),
            "end": claim.get("end"),
        },
        "verdict": review.get("verdict"),
        "review_reason": review.get("reason"),
        "review_export_url": f"/api/reviews/{review.get('id')}/export",
        "correction": notice.to_dict(),
        "disposition": match.disposition,
        "disposition_label": DISPOSITION_LABELS[match.disposition],
        "match_reason": match.reason,
        "still_valid_as_basis": match.disposition in STILL_VALID,
        "requires_recheck": match.disposition in BLOCKING,
        # The concrete citation from the original issued review — every impact
        # entry points back at this exact snapshot (key + half-open span).
        "original_citation": citation,
        "original_relation": old_relation,
        "original_reasons": list(old_reasons),
        "match": match.to_dict(),
        # Convenience projections of the match result.
        "effect_change": match.effect_change,
        "reanchored": match.anchor,
        "new_relation": match.new_relation,
        "new_reasons": list(match.new_reasons),
        "ambiguous_matches": list(match.candidates),
    }


def build_impact_report(reviews: Iterable[dict],
                        contexts: Sequence[tuple[CorrectionNotice, Corpus]] | None = None,
                        corrections: Sequence[CorrectionNotice] | None = None,
                        corpus: Corpus | None = None) -> dict:
    """Build the correction impact list over all issued reviews.

    Either pass ``contexts`` (notice + the corrected corpus each notice was
    evaluated against) or pass ``corrections`` together with a single corrected
    ``corpus``.  Reviews are the immutable review records stored by
    :class:`claimtether.review.Workspace`.
    """
    if contexts is None:
        if corrections is None or corpus is None:
            raise ValueError("provide contexts= or both corrections= and corpus=")
        contexts = [(notice, corpus) for notice in corrections]

    context_notices = [notice for notice, _ in contexts]
    items: list[dict] = []
    scanned = 0
    for review in reviews:
        if not isinstance(review, dict) or not review.get("id"):
            continue
        scanned += 1
        scope = (review.get("claim") or {}).get("scope")
        for selected in review.get("selected", []):
            if not isinstance(selected, dict):
                continue
            citation = selected.get("citation")
            if not isinstance(citation, dict) or not citation.get("key"):
                continue
            chosen = _contexts_for_citation(citation, contexts)
            if chosen is None:
                # Citation belongs to a paper edition the correction does not touch.
                continue
            notice, corrected_corpus = chosen
            match = match_citation(citation, notice, corrected_corpus, scope=scope)
            items.append(_build_item(review, selected, citation, notice, match))

    counts = {status: 0 for status in ALL_STATUSES}
    for item in items:
        counts[item["disposition"]] += 1

    affected_reviews: dict[str, dict] = {}
    claims_to_recheck: dict[tuple, dict] = {}
    for item in items:
        if not item["requires_recheck"]:
            continue
        rid = item["review_id"]
        review_entry = affected_reviews.setdefault(rid, {
            "review_id": rid,
            "manuscript_id": item["manuscript_id"],
            "claim": item["claim"],
            "verdict": item["verdict"],
            "review_export_url": item["review_export_url"],
            "blocking_citations": [],
        })
        review_entry["blocking_citations"].append({
            "key": item["original_citation"]["key"],
            "disposition": item["disposition"],
            "disposition_label": item["disposition_label"],
            "match_reason": item["match_reason"],
            "effect_change": item["effect_change"],
            "new_relation": item["new_relation"],
        })
        claim_key = (item["manuscript_id"], item["claim"].get("key"))
        claim_entry = claims_to_recheck.setdefault(claim_key, {
            "manuscript_id": item["manuscript_id"],
            "claim_key": item["claim"].get("key"),
            "claim_text": item["claim"].get("text"),
            "review_ids": [],
        })
        if rid not in claim_entry["review_ids"]:
            claim_entry["review_ids"].append(rid)

    report = {
        "format": REPORT_FORMAT,
        "corrections": [notice.to_dict() for notice in context_notices],
        "items": items,
        "summary": {
            "reviews_scanned": scanned,
            "items_total": len(items),
            "disposition_counts": counts,
            "basis_changed_citations": counts[BASIS_CHANGED],
            "moved_citations": counts[MOVED],
            "unchanged_citations": counts[UNCHANGED],
            "manual_location_citations": counts[MANUAL_LOCATION],
            "still_valid_citations": counts[UNCHANGED] + counts[MOVED],
            "affected_reviews": list(affected_reviews.values()),
            "claims_to_recheck": list(claims_to_recheck.values()),
        },
    }
    # Descriptive aliases for integrations that expect another list key.
    report["impact_list"] = items
    report["entries"] = items
    report["findings"] = items
    return report


# Descriptive aliases for callers that prefer verb-phrase entry points.
analyze_impact = build_impact_report
analyze_corrections = build_impact_report
impact_report = build_impact_report


def impact_cli(argv: Sequence[str] | None = None) -> int:
    """Command line entry point: build an impact report from a SQLite workspace."""
    import argparse
    import sys

    parser = argparse.ArgumentParser(
        prog="python -m claimtether impact",
        description="List issued reviews affected by a paper correction.",
    )
    parser.add_argument("--db", type=Path, default=Path("claimtether.sqlite3"))
    parser.add_argument("--corpus", type=Path,
                        default=Path(__file__).resolve().parents[2] / "fixtures" / "studies.json",
                        help="Corrected corpus in the studies.json format.")
    parser.add_argument("--corrections", type=Path, required=True,
                        help="JSON file with one or more CorrectionNotice objects.")
    parser.add_argument("--out", type=Path, default=None,
                        help="Write the report JSON here instead of stdout.")
    args = parser.parse_args(argv)

    # Imported here so the CLI does not pay the Workspace import cost for the
    # serve path and so ``python -m claimtether`` stays unchanged.
    from claimtether.review import Workspace
    from claimtether.discovery import LocalAdapter

    notices = load_corrections(args.corrections)
    corpus = Corpus.load(args.corpus)
    workspace = Workspace(args.db, corpus, LocalAdapter())
    report = build_impact_report(
        workspace.list_reviews(),
        contexts=[(notice, corpus) for notice in notices],
    )
    encoded = json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8")
    if args.out is not None:
        args.out.write_bytes(encoded + b"\n")
        print(f"impact report written to {args.out}", file=sys.stderr)
    else:
        sys.stdout.buffer.write(encoded + b"\n")
    return 0
