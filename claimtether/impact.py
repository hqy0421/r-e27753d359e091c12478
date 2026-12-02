"""Compatibility entry point for the correction impact engine.

The canonical implementation lives in :mod:`claimtether.correction`; this
module re-exports its public API so integrations can import either path.
"""

from claimtether.correction import (
    ALL_STATUSES,
    BLOCKING,
    DISPOSITION_LABELS,
    MANUAL_LOCATION,
    MOVED,
    BASIS_CHANGED,
    REPORT_FORMAT,
    STILL_VALID,
    UNCHANGED,
    CitationMatch,
    CorrectionNotice,
    analyze_corrections,
    analyze_impact,
    build_impact_report,
    corpus_from_payload,
    impact_cli,
    impact_report,
    load_corrections,
    match_citation,
    parse_citation_key,
)

__all__ = [
    "ALL_STATUSES", "BLOCKING", "DISPOSITION_LABELS", "MANUAL_LOCATION", "MOVED",
    "BASIS_CHANGED", "REPORT_FORMAT", "STILL_VALID", "UNCHANGED", "CitationMatch",
    "CorrectionNotice", "analyze_corrections", "analyze_impact", "build_impact_report",
    "corpus_from_payload", "impact_cli", "impact_report", "load_corrections",
    "match_citation", "parse_citation_key",
]
