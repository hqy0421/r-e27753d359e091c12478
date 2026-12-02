"""Plural-name compatibility shim for :mod:`claimtether.correction`."""

from claimtether.correction import *  # noqa: F401,F403
from claimtether.correction import (  # noqa: F401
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
