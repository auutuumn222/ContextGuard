"""Phase 3 service ports. Implementations must enforce server-owned identity."""

from enum import StrEnum
from typing import Protocol, Self

from pydantic import JsonValue, model_validator

from .agent import AgentResponse
from .common import ContractModel, NonBlank, Timestamp
from .interfaces import FeedbackService
from .knowledge import FeedbackRecord, KnowledgeRecord, UserContext
from .retrieval import Evidence
from .trace import TraceEvent


class PublicationStatus(StrEnum):
    PENDING = "pending"
    REJECTED = "rejected"
    APPROVED = "approved"
    VALIDATED = "validated"
    PUBLISHED = "published"
    FAILED = "failed"
    ROLLED_BACK = "rolled_back"


class PreparedSnapshot(ContractModel):
    snapshot_id: NonBlank
    previous_snapshot_id: NonBlank
    corpus_fingerprint: NonBlank
    dense_index_version: NonBlank
    sparse_index_version: NonBlank
    embedding_fingerprint: NonBlank

    @model_validator(mode="after")
    def validate_new_snapshot(self) -> Self:
        if self.snapshot_id == self.previous_snapshot_id:
            raise ValueError("a candidate snapshot must have a new ID")
        return self


class PublicationRecord(ContractModel):
    change_id: NonBlank
    feedback_id: NonBlank
    base_snapshot_id: NonBlank
    proposed_knowledge_ids: tuple[NonBlank, ...]
    status: PublicationStatus
    reviewer_id: NonBlank | None = None
    candidate: PreparedSnapshot | None = None
    regression_report_id: NonBlank | None = None
    regression_passed: bool | None = None
    audit_event_id: NonBlank

    @model_validator(mode="after")
    def validate_publication(self) -> Self:
        if self.candidate and self.candidate.previous_snapshot_id != self.base_snapshot_id:
            raise ValueError("candidate snapshot must match reviewed base")
        if self.status in {PublicationStatus.APPROVED, PublicationStatus.REJECTED,
                           PublicationStatus.VALIDATED, PublicationStatus.PUBLISHED,
                           PublicationStatus.ROLLED_BACK} and self.reviewer_id is None:
            raise ValueError("change requires an authorized reviewer")
        if self.status in {PublicationStatus.VALIDATED, PublicationStatus.PUBLISHED,
                           PublicationStatus.ROLLED_BACK} and (
            self.candidate is None or self.regression_report_id is None or self.regression_passed is not True
        ):
            raise ValueError("publication requires a prepared index and passing regression record")
        return self


class SnapshotReleaseService(Protocol):
    def prepare(self, *, actor: UserContext, change: PublicationRecord) -> PreparedSnapshot:
        """Prepare private SQLite snapshot and matching indexes after approval; AccessDenied or BackendError."""
        ...

    def activate(self, *, actor: UserContext, change: PublicationRecord) -> PublicationRecord:
        """Verify index and regression, then CAS active snapshot and audit. Conflict raises WriteConflict."""
        ...

    def rollback(self, *, actor: UserContext, change_id: str, expected_snapshot_id: str) -> PublicationRecord:
        """Re-point atomically to previous validated artifacts and append audit; stale pointers raise WriteConflict."""
        ...


class GovernanceService(FeedbackService, Protocol):
    def propose(
        self, feedback_id: str, *, actor: UserContext, expected_snapshot_id: str,
        proposed_versions: tuple[KnowledgeRecord, ...],
    ) -> PublicationRecord:
        """Stage candidate versions after checking ownership and ACL; no serving pointer changes."""
        ...

    def review_change(self, change_id: str, *, actor: UserContext, approved: bool,
                      at: Timestamp) -> PublicationRecord:
        """An authorized reviewer approves or rejects; repeats/stale status raise WriteConflict."""
        ...

    def validate_change(self, change_id: str, *, actor: UserContext) -> PublicationRecord:
        """Prepare an index and run regressions in an isolated workspace; retain original on failure."""
        ...


class DemoIdentity(ContractModel):
    preset_id: NonBlank
    display_name: NonBlank


class WebApplicationService(Protocol):
    """FastAPI provides trusted actors; Streamlit consumes the authorized HTTP service."""

    def list_demo_identities(self) -> tuple[DemoIdentity, ...]: ...

    def list_projects(self, actor: UserContext) -> frozenset[str]: ...

    def create_session(self, actor: UserContext, *, project_id: str | None, snapshot_id: str) -> str: ...

    def submit_question(self, actor: UserContext, *, session_id: str, query: str, as_of: Timestamp) -> AgentResponse: ...

    def reply_to_clarification(self, actor: UserContext, *, session_id: str, reply: str) -> AgentResponse: ...

    def get_answer(self, actor: UserContext, *, session_id: str, trace_id: str) -> AgentResponse: ...

    def get_evidence(self, actor: UserContext, *, session_id: str, trace_id: str, evidence_id: str) -> Evidence: ...

    def get_trace(self, actor: UserContext, *, session_id: str, trace_id: str) -> tuple[TraceEvent, ...]: ...

    def list_knowledge(self, actor: UserContext, *, snapshot_id: str, project_id: str | None) -> tuple[KnowledgeRecord, ...]: ...

    def get_version_history(self, actor: UserContext, *, snapshot_id: str, knowledge_id: str) -> tuple[KnowledgeRecord, ...]: ...

    def submit_feedback(self, actor: UserContext, feedback: FeedbackRecord) -> FeedbackRecord: ...

    def list_pending_changes(self, actor: UserContext) -> tuple[PublicationRecord, ...]: ...

    def list_publications(self, actor: UserContext) -> tuple[PublicationRecord, ...]: ...

    def get_regression_result(self, actor: UserContext, *, report_id: str) -> dict[str, JsonValue]: ...

    def get_evaluation_report(self, actor: UserContext, *, report_id: str) -> dict[str, JsonValue]: ...
