"""SQLite workflow state and append-only audit, with one transaction per transition."""

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from contextguard.contracts import BackendError, RecordNotFound


def now():
    return datetime.now(UTC)


def next_timestamp(record):
    return max(now(), record.updated_at + timedelta(microseconds=1))


def updated(model, **changes):
    return type(model).model_validate({**model.model_dump(), **changes})


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


class Transaction:
    def __init__(self, connection):
        self.connection = connection

    def optional(self, kind, key):
        row = self.connection.execute("SELECT payload FROM item WHERE kind=? AND id=?", (kind, key)).fetchone()
        return json.loads(row[0]) if row is not None else None

    def get(self, kind, key):
        result = self.optional(kind, key)
        if result is None:
            raise RecordNotFound("governance resource is unavailable")
        return result

    def put(self, kind, key, value):
        self.connection.execute(
            "INSERT INTO item VALUES (?, ?, ?) ON CONFLICT(kind, id) DO UPDATE SET payload=excluded.payload",
            (kind, key, encode(value)),
        )

    def rows(self, kind):
        return tuple(json.loads(row[0]) for row in self.connection.execute(
            "SELECT payload FROM item WHERE kind=? ORDER BY rowid", (kind,),
        ))

    def audit(self, action, actor, project, **details):
        event_id = uuid4().hex
        self.connection.execute("INSERT INTO audit(payload) VALUES (?)", (encode({
            "event_id": event_id, "at": now().isoformat(), "action": action, "actor_id": actor.user_id,
            "actor_role": actor.role, "project_id": project, **details,
        }),))
        return event_id

    def audit_history(self):
        return tuple(json.loads(row[0]) for row in self.connection.execute(
            "SELECT payload FROM audit ORDER BY sequence",
        ))

    def active(self):
        return self.get("pointer", "active")["snapshot_id"]

    def activate(self, snapshot_id):
        self.put("pointer", "active", {"snapshot_id": snapshot_id})


class WorkflowStore:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS item (
                    kind TEXT NOT NULL, id TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(kind, id)
                );
                CREATE TABLE IF NOT EXISTS audit (sequence INTEGER PRIMARY KEY, payload TEXT NOT NULL);
            """)

    @contextmanager
    def transaction(self, *, write=False):
        try:
            with closing(sqlite3.connect(self.path, timeout=10)) as connection, connection:
                connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield Transaction(connection)
        except sqlite3.Error:
            raise BackendError("governance database operation failed") from None
