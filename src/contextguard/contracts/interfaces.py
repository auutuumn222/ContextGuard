"""Module interfaces. Implementations must preserve the documented trust boundaries."""

from collections.abc import Sequence
from typing import Protocol

from .agent import AgentResponse, QueryRequest
from .common import Timestamp
from .evaluation import EvaluationResult, FormalEvaluationInput
from .knowledge import (
    FeedbackRecord, IngestionRequest, IngestionResult, KnowledgeChunk, KnowledgeRecord, UserContext,
)
from .model_io import LLMRequest, LLMResponse, ModelOrigin
from .retrieval import AuthorizedRetrievalRequest, RetrievalRequest, RetrievalResult
from .trace import TraceEvent


class KnowledgeRepository(Protocol):
    """Internal snapshot store. Missing records/snapshots raise RecordNotFound."""

    def get(self, knowledge_id: str, *, snapshot_id: str) -> KnowledgeRecord: ...

    def list_records(self, *, snapshot_id: str) -> Sequence[KnowledgeRecord]:
        """Enumerate internal policy inputs from one immutable snapshot."""
        ...

    def apply(self, *, operation_id: str, records: Sequence[KnowledgeRecord]) -> IngestionResult:
        """Publish atomically. Same operation and payload replay; conflicts raise WriteConflict."""
        ...


class KnowledgeIngestionService(Protocol):
    def ingest(self, request: IngestionRequest) -> IngestionResult:
        """Validate authorization and version chains before atomic publication."""
        ...


class SnapshotIndexRepository(KnowledgeRepository, Protocol):
    def list_chunks(self, knowledge_id: str, *, snapshot_id: str) -> Sequence[KnowledgeChunk]:
        """Read canonical chunks for a trusted build; absent/revoked raises RecordNotFound."""
        ...


class SnapshotPublisher(KnowledgeRepository, Protocol):
    def apply(
        self, *, operation_id: str, records: Sequence[KnowledgeRecord],
        expected_snapshot_id: str | None = None, publish_snapshot_id: str | None = None,
    ) -> IngestionResult:
        """Publish atomically with optional compare-and-set and an explicit new snapshot ID."""
        ...


class PermissionPolicy(Protocol):
    def authorize(
        self, request: RetrievalRequest, *, request_id: str, snapshot_id: str
    ) -> AuthorizedRetrievalRequest:
        """Use trusted identity and repository ACLs to issue a snapshot-bound grant.

        Raise AccessDenied for disallowed requested projects. Filter candidates by
        project, scope and role, including global records. Never widen the request.
        """
        ...


class Retriever(Protocol):
    def retrieve(self, request: AuthorizedRetrievalRequest) -> RetrievalResult:
        """Search only granted IDs in the granted snapshot; empty grant means no evidence.

        Apply temporal and status eligibility before ranking. Backend filters or
        scoped indexes must constrain both keyword and vector search.
        """
        ...


class EmbeddingProvider(Protocol):
    def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        """Return fixed-size vectors in input order. Empty input returns no vectors."""
        ...


class LLMProvider(Protocol):
    @property
    def origin(self) -> ModelOrigin: ...

    def complete(self, request: LLMRequest) -> LLMResponse:
        """Return a text completion or raise ModelError."""
        ...


class AgentRunner(Protocol):
    def run(self, request: QueryRequest) -> AgentResponse:
        """Honor the step limit and propagate observed model origins and safe outcome status."""
        ...


class TraceRecorder(Protocol):
    def record(self, event: TraceEvent) -> None:
        """Append one reviewed, observable event or raise BackendError."""
        ...


class FeedbackService(Protocol):
    def submit(self, feedback: FeedbackRecord, *, actor: UserContext) -> FeedbackRecord:
        """Create a submitted correction without changing the active knowledge snapshot."""
        ...

    def review(
        self, feedback_id: str, *, actor: UserContext, approved: bool,
        reviewed_at: Timestamp, expected_updated_at: Timestamp, note: str | None = None,
    ) -> FeedbackRecord:
        """Authorize review and compare-and-set the workflow state."""
        ...

    def apply(
        self, feedback_id: str, *, actor: UserContext, expected_updated_at: Timestamp
    ) -> FeedbackRecord:
        """Publish an approved correction only after the required regression checks."""
        ...

    def rollback(
        self, feedback_id: str, *, actor: UserContext, expected_updated_at: Timestamp
    ) -> FeedbackRecord:
        """Restore behavior through an auditable new version/snapshot."""
        ...


class Evaluator(Protocol):
    def evaluate(self, run: FormalEvaluationInput) -> EvaluationResult:
        """Score a formal run with the fixed case identity and snapshot."""
        ...
