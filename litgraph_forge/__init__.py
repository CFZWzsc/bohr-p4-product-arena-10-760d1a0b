"""litgraph_forge: Clean-room provenance-isolated literature knowledge-graph package."""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from .contract_auditor import AuditOutcome, AuditPolicy, ContractAuditor, QuoteVerifier
from .corpus_scanner import (
    ContractSpec,
    CorpusBundle,
    CorpusScanner,
    LocatorScheme,
    PaperRecord,
    SegmentRecord,
    read_text_utf8,
    safe_load_json,
    strip_ws,
    write_json_atomic,
)
from .graph_query_engine import GraphQueryEngine

__all__ = [
    "AuditOutcome",
    "AuditPolicy",
    "ContractAuditor",
    "ContractSpec",
    "CorpusBundle",
    "CorpusScanner",
    "GraphQueryEngine",
    "LocatorScheme",
    "PaperRecord",
    "QuoteVerifier",
    "SegmentRecord",
    "read_text_utf8",
    "safe_load_json",
    "strip_ws",
    "write_json_atomic",
]

__version__ = "2.0.0"
