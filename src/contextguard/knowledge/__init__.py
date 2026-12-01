"""SQLite knowledge governance, document import and server-side permissions."""

from contextguard.contracts import KnowledgeChunk

from .ingestion import (
    DocumentError,
    DocumentIngestionService,
    FileIngestionReport,
    QuarantinedDocument,
    parse_document,
)
from .policy import PROJECT_IDS, KnowledgeAccessRules, KnowledgePermissionPolicy, classify_evidence
from .repository import SQLiteKnowledgeRepository

__all__ = [
    "PROJECT_IDS",
    "DocumentError",
    "DocumentIngestionService",
    "FileIngestionReport",
    "KnowledgeAccessRules",
    "KnowledgeChunk",
    "KnowledgePermissionPolicy",
    "QuarantinedDocument",
    "SQLiteKnowledgeRepository",
    "classify_evidence",
    "parse_document",
]
