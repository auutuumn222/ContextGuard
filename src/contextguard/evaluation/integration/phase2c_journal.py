"""Durable case checkpoints, API reservations and spend accounting."""

from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from threading import RLock

from contextguard.contracts import LLMRequest, LLMResponse


def now() -> str:
    return datetime.now(UTC).isoformat()


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value) -> str:
    return sha256(encode(value).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Budget:
    max_requests: int | None
    max_tokens: int | None
    max_cost: Decimal | None
    input_price: Decimal | None
    output_price: Decimal | None
    prompt_overhead: int

    def cost(self, prompt: int, completion: int) -> Decimal | None:
        if self.input_price is None or self.output_price is None:
            return None
        return (prompt * self.input_price + completion * self.output_price) / 1_000_000

    def reservation(self, request: LLMRequest) -> tuple[int, int]:
        prompt = sum(len(message.content.encode("utf-8")) for message in request.messages)
        if request.max_completion_tokens is None:
            raise ValueError("a completion token limit is required")
        return prompt + self.prompt_overhead, request.max_completion_tokens


class Pause(Exception):
    """A safe checkpoint requiring a later invocation or configuration change."""


@contextmanager
def exclusive_run(output: Path):
    with closing(sqlite3.connect(output / "writer.sqlite", timeout=0)) as lease:
        try:
            lease.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError:
            raise ValueError("the output directory is in use by another process") from None
        yield


class Journal:
    def __init__(self, db: sqlite3.Connection, budget: Budget) -> None:
        self.db = db
        self.db.row_factory = sqlite3.Row
        self.budget = budget
        self.lock = RLock()
        self.paused: str | None = None
        db.executescript("""
            CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS attempts (
                id INTEGER PRIMARY KEY, method TEXT, case_id TEXT, started_at TEXT,
                finished_at TEXT, result TEXT
            );
            CREATE TABLE IF NOT EXISTS requests (
                attempt_id INTEGER REFERENCES attempts(id), request_index INTEGER NOT NULL DEFAULT 0,
                fingerprint TEXT, prompt INTEGER, completion INTEGER, response TEXT,
                finished_at TEXT, outcome TEXT, status_code INTEGER,
                PRIMARY KEY (attempt_id, request_index)
            );
        """)
        columns = {row["name"] for row in db.execute("PRAGMA table_info(requests)")}
        if "request_index" not in columns:
            db.executescript("""
                BEGIN;
                ALTER TABLE requests RENAME TO requests_v1;
                CREATE TABLE requests (
                    attempt_id INTEGER REFERENCES attempts(id), request_index INTEGER NOT NULL DEFAULT 0,
                    fingerprint TEXT, prompt INTEGER, completion INTEGER, response TEXT,
                    finished_at TEXT, outcome TEXT, status_code INTEGER,
                    PRIMARY KEY (attempt_id, request_index)
                );
                INSERT INTO requests SELECT attempt_id, 0, fingerprint, prompt, completion, response,
                    finished_at, outcome, status_code FROM requests_v1;
                DROP TABLE requests_v1;
                COMMIT;
            """)

    def get(self, key: str):
        with self.lock:
            row = self.db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else None

    def put(self, key: str, value) -> None:
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO metadata VALUES (?, ?)", (key, encode(value)))

    def start(self, method: str, case_id: str) -> int:
        with self.lock, self.db:
            cursor = self.db.execute(
                "INSERT INTO attempts (method, case_id, started_at) VALUES (?, ?, ?)",
                (method, case_id, now()),
            )
            return cursor.lastrowid

    def finish(self, attempt_id: int, result: dict) -> None:
        with self.lock, self.db:
            self.db.execute(
                "UPDATE attempts SET finished_at=?, result=? WHERE id=?",
                (now(), encode(result), attempt_id),
            )

            if result["detail"] == "unbound_citation_label":
                self.db.execute(
                    "UPDATE requests SET outcome='unbound_citation_label' WHERE attempt_id=? AND outcome='response'",
                    (attempt_id,),
                )

    def attempts(self) -> list[dict]:
        with self.lock:
            return [
                {**dict(row), "result": json.loads(row["result"]) if row["result"] else None}
                for row in self.db.execute("SELECT * FROM attempts ORDER BY id")
            ]

    def requests(self) -> list[dict]:
        columns = ("r.attempt_id, r.request_index, a.method, a.case_id, r.prompt, r.completion, "
                   "r.finished_at, r.outcome, r.status_code, r.response")
        with self.lock:
            rows = self.db.execute(
                f"SELECT {columns} FROM requests r JOIN attempts a ON a.id=r.attempt_id "
                "ORDER BY r.attempt_id, r.request_index"
            )
            result = []
            for row in rows:
                item = dict(row)
                raw = item.pop("response")
                payload = json.loads(raw) if raw else {}
                item.update(actual_model=payload.get("model"), usage=payload.get("usage"))
                result.append(item)
            return result

    def request_for(self, attempt_id: int) -> sqlite3.Row | None:
        with self.lock:
            return self.db.execute(
                "SELECT status_code FROM requests WHERE attempt_id=? ORDER BY request_index DESC LIMIT 1",
                (attempt_id,),
            ).fetchone()

    def spend(self) -> dict:
        requests = self.requests()
        prompt = completion = tokens = unknown = 0
        actual_prompt = actual_completion = actual_tokens = 0
        for request in requests:
            usage = request["usage"]
            if usage is None:
                unknown += 1
                prompt += request["prompt"]
                completion += request["completion"]
                tokens += request["prompt"] + request["completion"]
            else:
                prompt += usage["prompt_tokens"]
                completion += usage["completion_tokens"]
                tokens += max(usage["total_tokens"], usage["prompt_tokens"] + usage["completion_tokens"])
                actual_prompt += usage["prompt_tokens"]
                actual_completion += usage["completion_tokens"]
                actual_tokens += usage["total_tokens"]
        cost = self.budget.cost(prompt, completion)
        actual_cost = self.budget.cost(actual_prompt, actual_completion) if len(requests) > unknown else None
        return {
            "requests_reserved": len(requests), "requests_without_usage": unknown,
            "tokens_accounted_for_budget": tokens, "cost_accounted_for_budget": str(cost) if cost is not None else None,
            "reported_total_tokens": actual_tokens if len(requests) > unknown else None,
            "cost_from_reported_usage": str(actual_cost) if actual_cost is not None else None,
        }

    def reserve(
        self, attempt_id: int, request: LLMRequest, *, request_index: int = 0, replay: bool = True,
    ) -> LLMResponse | None:
        fingerprint = digest(request.model_dump(mode="json"))
        prompt, completion = self.budget.reservation(request)
        with self.lock, self.db:
            if reason := self.get("invalidated"):
                raise Pause(reason)
            match = self.db.execute("""
                SELECT r.response, r.fingerprint FROM requests r
                JOIN attempts a ON a.id=r.attempt_id JOIN attempts target ON target.id=?
                WHERE a.method=target.method AND a.case_id=target.case_id
                  AND r.outcome='response' ORDER BY r.attempt_id DESC LIMIT 1
            """, (attempt_id,)).fetchone() if replay else None
            if match:
                if match["fingerprint"] != fingerprint:
                    raise Pause("checkpoint_prompt_mismatch")
                return LLMResponse.model_validate_json(match["response"])
            if self.paused:
                raise Pause(self.paused)
            spend = self.spend()
            limits = self.budget
            over = None
            if limits.max_requests is not None and spend["requests_reserved"] >= limits.max_requests:
                over = "request_budget_exhausted"
            elif limits.max_tokens is not None and spend["tokens_accounted_for_budget"] + prompt + completion > limits.max_tokens:
                over = "token_budget_exhausted"
            elif limits.max_cost is not None:
                reserved_cost = limits.cost(prompt, completion)
                if Decimal(spend["cost_accounted_for_budget"]) + reserved_cost > limits.max_cost:
                    over = "cost_budget_exhausted"
            if over:
                raise Pause(over)
            self.db.execute(
                "INSERT INTO requests (attempt_id, request_index, fingerprint, prompt, completion) VALUES (?, ?, ?, ?, ?)",
                (attempt_id, request_index, fingerprint, prompt, completion),
            )
            return None

    def finish_request(self, attempt_id: int, outcome: str, *, response: LLMResponse | None = None,
                       status_code: int | None = None, request_index: int = 0) -> str:
        with self.lock, self.db:
            if response:
                configured = self.get("observed_model")
                if configured is None:
                    self.db.execute("INSERT INTO metadata VALUES ('observed_model', ?)", (encode(response.model),))
                elif configured != response.model:
                    outcome = "model_version_mismatch"
                    self.db.execute("INSERT OR REPLACE INTO metadata VALUES ('invalidated', ?)", (encode(outcome),))
                reserved = self.db.execute(
                    "SELECT prompt, completion FROM requests WHERE attempt_id=? AND request_index=?",
                    (attempt_id, request_index),
                ).fetchone()
                if response.usage and (
                    response.usage.prompt_tokens > reserved["prompt"]
                    or response.usage.completion_tokens > reserved["completion"]
                    or response.usage.total_tokens > reserved["prompt"] + reserved["completion"]
                ) and (self.budget.max_tokens is not None or self.budget.max_cost is not None):
                    self.paused = "provider_exceeded_reservation"
            self.db.execute(
                "UPDATE requests SET finished_at=?, outcome=?, response=?, status_code=? "
                "WHERE attempt_id=? AND request_index=?",
                (now(), outcome, response.model_dump_json() if response else None, status_code,
                 attempt_id, request_index),
            )
            return outcome
