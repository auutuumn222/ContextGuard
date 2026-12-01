"""Parse knowledge documents and publish them through a trusted service."""

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from contextguard.contracts import (
    IngestionRequest, IngestionResult, KnowledgeRecord, UserContext, WriteConflict,
)
from contextguard.contracts.common import Timestamp

from .policy import PROJECT_IDS, KnowledgeAccessRules
from .repository import SQLiteKnowledgeRepository, import_fingerprint
from .text import normalize_text, stable_id

_KEY = re.compile(r"[a-z_][a-z_0-9]*")
_KNOWN_FIELDS = frozenset(KnowledgeRecord.model_fields)
_TIMESTAMP = TypeAdapter(Timestamp)


class DocumentError(ValueError):
    def __init__(self, code: str, fields: tuple[str, ...] = ()) -> None:
        super().__init__(code)
        self.code = code
        self.fields = fields


@dataclass(frozen=True, slots=True)
class QuarantinedDocument:
    path: Path
    code: str
    fields: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FileIngestionReport:
    result: IngestionResult | None
    quarantined: tuple[QuarantinedDocument, ...]


def _unique_object(items: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in items:
        if key in result:
            raise DocumentError("duplicate_metadata")
        result[key] = value
    return result


def _invalid_constant(_: str) -> object:
    raise DocumentError("invalid_json")


def _parse_json(value: str) -> object:
    try:
        result = json.loads(value, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
        json.dumps(result, ensure_ascii=False).encode("utf-8")
        return result
    except UnicodeError:
        raise DocumentError("invalid_document_encoding") from None
    except DocumentError:
        raise
    except (ValueError, RecursionError):
        raise DocumentError("invalid_json") from None


def _scalar(value: str) -> object:
    if value.startswith('"'):
        decoded = _parse_json(value)
        if not isinstance(decoded, str):
            raise DocumentError("invalid_front_matter")
        return decoded
    if value.startswith("'"):
        if re.fullmatch(r"'(?:[^']|'')*'", value) is None:
            raise DocumentError("invalid_front_matter")
        return value[1:-1].replace("''", "'")
    if value in {"null", "~"}:
        return None
    if re.fullmatch(r"[0-9]+", value):
        try:
            return int(value)
        except ValueError:
            raise DocumentError("invalid_front_matter") from None
    if not value or value.startswith(("{", "[", "|", ">", "!", "&", "*", "#")):
        raise DocumentError("invalid_front_matter")
    return value


def _front_matter(lines: list[str]) -> dict:
    metadata = {}
    role_block = None
    in_role_block = False
    for line in lines:
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        if value.startswith("- ") and in_role_block:
            role_block.append(_scalar(value[2:].strip()))
            continue
        key, separator, raw = line.partition(":")
        if not separator or not _KEY.fullmatch(key):
            raise DocumentError("invalid_front_matter")
        if key in metadata:
            raise DocumentError("duplicate_metadata")
        raw = raw.strip()
        in_role_block = not raw and key == "allowed_roles"
        if in_role_block:
            role_block = []
            metadata[key] = role_block
        elif raw.startswith("[") and raw.endswith("]") and key == "allowed_roles":
            entries = raw[1:-1].strip()
            if entries.startswith('"'):
                metadata[key] = _parse_json(raw)
            else:
                metadata[key] = [_scalar(item.strip()) for item in entries.split(",")] if entries else []
        else:
            metadata[key] = _scalar(raw)
    if role_block == []:
        raise DocumentError("missing_metadata", ("allowed_roles",))
    return metadata


def _read_document(path: Path) -> tuple[dict, object]:
    extension = path.suffix.lower()
    if extension not in {".md", ".markdown", ".txt", ".json"}:
        raise DocumentError("unsupported_format")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        raise DocumentError("unreadable_document") from None
    if extension == ".json":
        data = _parse_json(text)
        if not isinstance(data, dict):
            raise DocumentError("invalid_json_document")
        if "metadata" in data:
            if set(data) != {"metadata", "content"} or not isinstance(data["metadata"], dict):
                raise DocumentError("invalid_json_document")
            if "content" in data["metadata"]:
                raise DocumentError("duplicate_metadata")
            return data["metadata"], data["content"]
        content = data.pop("content", None)
        return data, content

    lines = text.split("\n")
    if lines[0].strip() != "---":
        return {}, text
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            return _front_matter(lines[1:index]), "\n".join(lines[index + 1:])
    raise DocumentError("unclosed_front_matter")


def parse_document(
    path: str | Path, *, recorded_at: datetime | str, project_ids: frozenset[str] = PROJECT_IDS,
) -> KnowledgeRecord:
    """Parse one document, or raise a safe error suitable for an import report."""
    recorded_at = _TIMESTAMP.validate_python(recorded_at)
    path = Path(path)
    metadata, content = _read_document(path)
    metadata = metadata.copy()
    required = {"scope", "topic", "version", "source_type", "source_uri", "authority_level",
                "effective_from", "allowed_roles"}
    if metadata.get("scope") == "project":
        required.add("project_id")
    missing = tuple(sorted(required - metadata.keys()))
    if missing:
        raise DocumentError("missing_metadata", missing)
    if metadata.keys() - _KNOWN_FIELDS:
        raise DocumentError("unknown_metadata")
    if not isinstance(content, str):
        raise DocumentError("invalid_content")
    content = normalize_text(content)
    if not content.strip():
        raise DocumentError("invalid_content")
    for field in ("source_uri", "version", "scope"):
        if not isinstance(metadata[field], str) or not metadata[field].strip():
            raise DocumentError("invalid_metadata", (field,))
        metadata[field] = metadata[field].strip()

    metadata.setdefault("project_id", None)
    project = metadata["project_id"]
    if project is not None:
        if not isinstance(project, str) or project.strip() not in project_ids:
            raise DocumentError("unknown_project", ("project_id",))
        metadata["project_id"] = project = project.strip()

    document = metadata.setdefault("document_id", stable_id("doc", metadata["source_uri"]))
    if not isinstance(document, str) or not document.strip():
        raise DocumentError("invalid_metadata", ("document_id",))
    knowledge_id = stable_id("knowledge", document.strip(), metadata["scope"], project or "",
                             metadata["version"])
    if metadata.setdefault("knowledge_id", knowledge_id) != knowledge_id:
        raise DocumentError("invalid_metadata", ("knowledge_id",))
    metadata.setdefault("title", metadata["topic"])
    metadata.setdefault("status", "pending")
    metadata.setdefault("created_at", recorded_at)
    metadata.setdefault("updated_at", metadata["created_at"])
    try:
        return KnowledgeRecord.model_validate(dict(metadata, content=content))
    except ValidationError as exc:
        fields = {error["loc"][0] for error in exc.errors() if error["loc"]}
        raise DocumentError("invalid_metadata", tuple(sorted(fields & _KNOWN_FIELDS))) from None


class DocumentIngestionService:
    """Validate publisher scope and ingest either contract records or local files."""

    def __init__(
        self, repository: SQLiteKnowledgeRepository, *,
        rules: KnowledgeAccessRules = KnowledgeAccessRules(),
    ) -> None:
        self.repository = repository
        self.rules = rules

    def ingest(
        self, request: IngestionRequest, *, expected_snapshot_id: str | None = None,
        publish_snapshot_id: str | None = None,
    ) -> IngestionResult:
        if not isinstance(request, IngestionRequest):
            raise TypeError("a server-composed IngestionRequest is required")
        self.rules.authorize_projects(request.user_context, frozenset())
        for record in request.records:
            self.rules.authorize_write(request.user_context, record)
            self.rules.validate_roles(record)
        return self.repository.apply(
            operation_id=request.operation_id, records=request.records,
            expected_snapshot_id=expected_snapshot_id, publish_snapshot_id=publish_snapshot_id,
        )

    def ingest_files(
        self, paths: Iterable[str | Path], *, operation_id: str, actor: UserContext,
        recorded_at: datetime | str,
    ) -> FileIngestionReport:
        self.rules.authorize_projects(actor, frozenset())
        recorded_at = _TIMESTAMP.validate_python(recorded_at)
        records: dict[str, KnowledgeRecord] = {}
        quarantined = []
        for path in map(Path, paths):
            try:
                record = parse_document(path, recorded_at=recorded_at, project_ids=self.rules.projects)
                self.rules.authorize_write(actor, record)
                if not record.allowed_roles <= self.rules.roles:
                    raise DocumentError("unknown_role", ("allowed_roles",))
                if record.knowledge_id in records:
                    if import_fingerprint(records[record.knowledge_id]) != import_fingerprint(record):
                        raise WriteConflict("batch contains conflicting copies of a source version")
                    continue
                records[record.knowledge_id] = record
            except DocumentError as exc:
                quarantined.append(QuarantinedDocument(path, exc.code, exc.fields))
        result = self.repository.apply_import(
            operation_id=operation_id, records=tuple(records.values())
        ) if records else None
        return FileIngestionReport(result, tuple(quarantined))
