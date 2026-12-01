"""Internal SQLite repository with immutable, snapshot-addressed revisions."""

import hashlib
import json
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from pydantic import TypeAdapter

from contextguard.contracts import (
    AuthorizedRetrievalRequest,
    BackendError,
    EvidenceEligibility,
    IngestionResult,
    KnowledgeChunk,
    KnowledgeRecord,
    KnowledgeStatus,
    RecordNotFound,
    WriteConflict,
)
from contextguard.contracts.common import Timestamp

from .policy import PROJECT_IDS, classify_evidence, is_effective
from .text import split_text, stable_id
from .versions import FORMAL_STATUSES, plan_changes

_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS snapshots (
    revision INTEGER PRIMARY KEY,
    snapshot_id TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS contents (
    content_hash TEXT PRIMARY KEY,
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chunks (
    content_hash TEXT NOT NULL REFERENCES contents,
    ordinal INTEGER NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (content_hash, ordinal)
);
CREATE TABLE IF NOT EXISTS knowledge_revisions (
    knowledge_id TEXT NOT NULL,
    revision INTEGER NOT NULL REFERENCES snapshots,
    content_hash TEXT NOT NULL REFERENCES contents,
    metadata TEXT NOT NULL,
    PRIMARY KEY (knowledge_id, revision)
);
CREATE INDEX IF NOT EXISTS revisions_by_snapshot ON knowledge_revisions (revision);
CREATE TABLE IF NOT EXISTS operations (
    operation_id TEXT PRIMARY KEY,
    payload_hash TEXT NOT NULL,
    snapshot_id TEXT NOT NULL REFERENCES snapshots (snapshot_id),
    knowledge_ids TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS file_imports (
    knowledge_id TEXT PRIMARY KEY,
    payload_hash TEXT NOT NULL
);
INSERT INTO snapshots (snapshot_id)
SELECT lower(hex(randomblob(16))) WHERE NOT EXISTS (SELECT 1 FROM snapshots);
COMMIT;
"""
_TIMESTAMP = TypeAdapter(Timestamp)


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _metadata(record: KnowledgeRecord) -> dict:
    data = record.model_dump(mode="json", exclude={"content", "allowed_roles"})
    data["allowed_roles"] = sorted(record.allowed_roles)
    return data


def _record_payload(record: KnowledgeRecord) -> dict:
    return dict(_metadata(record), content=record.content)


def import_fingerprint(record: KnowledgeRecord) -> str:
    payload = _record_payload(record)
    del payload["created_at"], payload["updated_at"]
    return stable_id("file", _json(payload))


class SQLiteKnowledgeRepository:
    """File-backed, trusted store. User-facing callers must go through a permission policy."""

    def __init__(self, path: str | Path, *, project_ids: frozenset[str] = PROJECT_IDS) -> None:
        if not str(path) or str(path) == ":memory:":
            raise ValueError("a SQLite file path is required")
        self.path = Path(path).resolve()
        self.project_ids = frozenset(project_ids)
        with self._connect() as connection:
            connection.executescript(_SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        try:
            connection = sqlite3.connect(self.path, timeout=10)
            try:
                connection.row_factory = sqlite3.Row
                connection.execute("PRAGMA foreign_keys = ON")
                with connection:
                    yield connection
            finally:
                connection.close()
        except sqlite3.Error as exc:
            raise BackendError("SQLite knowledge operation failed") from exc

    @staticmethod
    def _revision(connection: sqlite3.Connection, snapshot_id: str) -> int:
        row = connection.execute(
            "SELECT revision FROM snapshots WHERE snapshot_id = ?", (snapshot_id,)
        ).fetchone()
        if row is None:
            raise RecordNotFound("knowledge snapshot not found")
        return row["revision"]

    @staticmethod
    def _latest(connection: sqlite3.Connection) -> sqlite3.Row:
        return connection.execute(
            "SELECT revision, snapshot_id FROM snapshots ORDER BY revision DESC LIMIT 1"
        ).fetchone()

    @staticmethod
    def _read(
        connection: sqlite3.Connection, revision: int, ids: Sequence[str] | None = None
    ) -> list[tuple[KnowledgeRecord, str]]:
        encoded = _json(list(ids)) if ids is not None else None
        rows = connection.execute(
            """
            WITH visible AS (
                SELECT knowledge_id, MAX(revision) AS revision
                FROM knowledge_revisions
                WHERE revision <= ?
                  AND (? IS NULL OR knowledge_id IN (SELECT value FROM json_each(?)))
                GROUP BY knowledge_id
            )
            SELECT metadata, contents.content_hash, contents.body
            FROM visible
            JOIN knowledge_revisions USING (knowledge_id, revision)
            JOIN contents ON contents.content_hash = knowledge_revisions.content_hash
            ORDER BY visible.knowledge_id
            """,
            (revision, encoded, encoded),
        )
        return [
            (KnowledgeRecord.model_validate({**json.loads(row["metadata"]), "content": row["body"]}),
             row["content_hash"])
            for row in rows
        ]

    def latest_snapshot_id(self) -> str:
        with self._connect() as connection:
            return self._latest(connection)["snapshot_id"]

    def list_snapshots(self) -> tuple[str, ...]:
        with self._connect() as connection:
            rows = connection.execute("SELECT snapshot_id FROM snapshots ORDER BY revision")
            return tuple(row["snapshot_id"] for row in rows)

    def get(self, knowledge_id: str, *, snapshot_id: str) -> KnowledgeRecord:
        with self._connect() as connection:
            rows = self._read(connection, self._revision(connection, snapshot_id), (knowledge_id,))
            if not rows:
                raise RecordNotFound("knowledge version not found")
            return rows[0][0]

    def list_records(self, *, snapshot_id: str) -> tuple[KnowledgeRecord, ...]:
        with self._connect() as connection:
            return tuple(record for record, _ in self._read(
                connection, self._revision(connection, snapshot_id)
            ))

    def query_records(
        self, *, snapshot_id: str, space: str, topic: str | None = None
    ) -> tuple[KnowledgeRecord, ...]:
        """Trusted lookup in one project or in the global space."""
        if space != "global" and space not in self.project_ids:
            raise ValueError("unknown knowledge space")
        return tuple(
            record for record in self.list_records(snapshot_id=snapshot_id)
            if (record.project_id or "global") == space and (topic is None or record.topic == topic)
        )

    def list_effective(
        self, *, snapshot_id: str, as_of: datetime | str, include_history: bool = False
    ) -> tuple[KnowledgeRecord, ...]:
        instant = _TIMESTAMP.validate_python(as_of)
        statuses = FORMAL_STATUSES if include_history else {KnowledgeStatus.ACTIVE}
        return tuple(
            record for record in self.list_records(snapshot_id=snapshot_id)
            if record.status in statuses and is_effective(record, instant)
        )

    def list_pending(self, *, snapshot_id: str) -> tuple[KnowledgeRecord, ...]:
        return tuple(
            record for record in self.list_records(snapshot_id=snapshot_id)
            if record.status == KnowledgeStatus.PENDING
        )

    def version_history(
        self, knowledge_id: str, *, snapshot_id: str
    ) -> tuple[KnowledgeRecord, ...]:
        records = self.list_records(snapshot_id=snapshot_id)
        by_id = {record.knowledge_id: record for record in records}
        if knowledge_id not in by_id:
            raise RecordNotFound("knowledge version not found")
        root = by_id[knowledge_id]
        while root.supersedes is not None:
            root = by_id[root.supersedes]
        successors = {record.supersedes: record for record in records}
        history = [root]
        while history[-1].knowledge_id in successors:
            history.append(successors[history[-1].knowledge_id])
        return tuple(history)

    @staticmethod
    def _chunks(
        connection: sqlite3.Connection, knowledge_id: str, content_hash: str
    ) -> tuple[KnowledgeChunk, ...]:
        rows = connection.execute(
            "SELECT ordinal, body FROM chunks WHERE content_hash = ? ORDER BY ordinal",
            (content_hash,),
        )
        return tuple(
            KnowledgeChunk(knowledge_id, stable_id("chunk", knowledge_id, str(row["ordinal"]),
                                                   row["body"]), row["ordinal"], row["body"])
            for row in rows
        )

    def list_chunks(self, knowledge_id: str, *, snapshot_id: str) -> tuple[KnowledgeChunk, ...]:
        """Trusted index build lookup; revoked content is unavailable to the index."""
        with self._connect() as connection:
            rows = self._read(connection, self._revision(connection, snapshot_id), (knowledge_id,))
            if not rows or rows[0][0].status == KnowledgeStatus.REVOKED:
                raise RecordNotFound("knowledge chunks not found")
            return self._chunks(connection, knowledge_id, rows[0][1])

    def authorized_chunks(
        self, grant: AuthorizedRetrievalRequest
    ) -> tuple[tuple[KnowledgeRecord, KnowledgeChunk, EvidenceEligibility], ...]:
        """Read eligible chunks from a grant issued by the server-side policy."""
        if not isinstance(grant, AuthorizedRetrievalRequest):
            raise TypeError("a server-issued retrieval grant is required")
        instant = _TIMESTAMP.validate_python(grant.as_of)
        with self._connect() as connection:
            revision = self._revision(connection, grant.knowledge_snapshot_id)
            output = []
            for record, digest in self._read(connection, revision, sorted(grant.candidate_knowledge_ids)):
                if record.project_id is not None and record.project_id not in grant.project_ids:
                    continue
                eligibility = classify_evidence(
                    record, as_of=instant, include_history=grant.include_history,
                    include_pending=grant.include_pending,
                )
                if eligibility is not None:
                    output.extend(
                        (record, chunk, eligibility)
                        for chunk in self._chunks(connection, record.knowledge_id, digest)
                    )
            return tuple(output)

    @staticmethod
    def _save(connection: sqlite3.Connection, revision: int, record: KnowledgeRecord) -> None:
        digest = hashlib.sha256(record.content.encode("utf-8")).hexdigest()
        inserted = connection.execute(
            "INSERT INTO contents VALUES (?, ?) ON CONFLICT (content_hash) DO NOTHING",
            (digest, record.content),
        )
        if inserted.rowcount:
            connection.executemany(
                "INSERT INTO chunks VALUES (?, ?, ?)",
                ((digest, ordinal, body) for ordinal, body in enumerate(split_text(record.content))),
            )
        connection.execute(
            "INSERT INTO knowledge_revisions VALUES (?, ?, ?, ?)",
            (record.knowledge_id, revision, digest, _json(_metadata(record))),
        )

    def apply(
        self, *, operation_id: str, records: Sequence[KnowledgeRecord],
        expected_snapshot_id: str | None = None,
        publish_snapshot_id: str | None = None,
    ) -> IngestionResult:
        return self._publish(
            operation_id, records, expected_snapshot_id=expected_snapshot_id,
            publish_snapshot_id=publish_snapshot_id,
        )

    def apply_import(
        self, *, operation_id: str, records: Sequence[KnowledgeRecord]
    ) -> IngestionResult:
        """Publish normalized file imports once, independently of the import clock."""
        return self._publish(operation_id, records, file_import=True)

    def _publish(
        self, operation_id: str, records: Sequence[KnowledgeRecord], *,
        expected_snapshot_id: str | None = None, publish_snapshot_id: str | None = None,
        file_import: bool = False,
    ) -> IngestionResult:
        if not isinstance(operation_id, str) or not operation_id.strip():
            raise ValueError("operation_id must be non-blank")
        if expected_snapshot_id is not None and (
            not isinstance(expected_snapshot_id, str) or not expected_snapshot_id.strip()
        ):
            raise ValueError("expected_snapshot_id must be non-blank")
        if publish_snapshot_id is not None and (
            not isinstance(publish_snapshot_id, str) or not publish_snapshot_id.strip()
            or publish_snapshot_id != publish_snapshot_id.strip()
        ):
            raise ValueError("publish_snapshot_id must be non-blank without surrounding spaces")
        operation_id = operation_id.strip()
        incoming = tuple(KnowledgeRecord.model_validate(record.model_dump()) for record in records)
        ids = tuple(record.knowledge_id for record in incoming)
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate knowledge ID in publication batch")
        if any(record.project_id is not None and record.project_id not in self.project_ids
               for record in incoming):
            raise ValueError("unknown knowledge project")
        if file_import:
            fingerprints = {record.knowledge_id: import_fingerprint(record) for record in incoming}
            payload_hash = stable_id("import-operation", _json(list(fingerprints.values())))
        else:
            payload = [_json(expected_snapshot_id), _json([_record_payload(r) for r in incoming])]
            if publish_snapshot_id is not None:
                payload.append(_json(publish_snapshot_id))
            payload_hash = stable_id("operation", *payload)

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            replay = connection.execute(
                "SELECT * FROM operations WHERE operation_id = ?", (operation_id,)
            ).fetchone()
            if replay is not None:
                if replay["payload_hash"] != payload_hash:
                    raise WriteConflict("operation ID already has a different payload")
                return IngestionResult(snapshot_id=replay["snapshot_id"],
                                       knowledge_ids=json.loads(replay["knowledge_ids"]))

            latest = self._latest(connection)
            snapshot_id = latest["snapshot_id"]
            if expected_snapshot_id is not None and expected_snapshot_id != snapshot_id:
                raise WriteConflict("knowledge snapshot has changed")
            if publish_snapshot_id is not None and connection.execute(
                "SELECT 1 FROM snapshots WHERE snapshot_id = ?", (publish_snapshot_id,)
            ).fetchone():
                raise WriteConflict("publish snapshot ID already exists")
            existing = {record.knowledge_id: record for record, _ in self._read(
                connection, latest["revision"]
            )}
            if file_import:
                unseen = []
                for record in incoming:
                    digest = fingerprints[record.knowledge_id]
                    prior = connection.execute(
                        "SELECT payload_hash FROM file_imports WHERE knowledge_id = ?",
                        (record.knowledge_id,),
                    ).fetchone()
                    if prior is not None:
                        if digest != prior["payload_hash"]:
                            raise WriteConflict("source version has a different import payload")
                        continue
                    if record.knowledge_id in existing and existing[record.knowledge_id] != record:
                        raise WriteConflict("source version already exists outside file imports")
                    connection.execute(
                        "INSERT INTO file_imports VALUES (?, ?)", (record.knowledge_id, digest)
                    )
                    unseen.append(record)
                incoming = tuple(unseen)
            changes = plan_changes(existing, incoming)
            if changes or publish_snapshot_id is not None:
                snapshot_id = publish_snapshot_id or uuid4().hex
                new = connection.execute(
                    "INSERT INTO snapshots (snapshot_id) VALUES (?)", (snapshot_id,)
                )
                for record in changes.values():
                    self._save(connection, new.lastrowid, record)
            connection.execute(
                "INSERT INTO operations VALUES (?, ?, ?, ?)",
                (operation_id, payload_hash, snapshot_id, _json(ids)),
            )
            return IngestionResult(snapshot_id=snapshot_id, knowledge_ids=ids)
