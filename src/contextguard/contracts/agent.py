"""Agent input, bounded state and evidence-linked responses."""

from enum import StrEnum
from typing import Literal, Self

from pydantic import Field, JsonValue, NonNegativeInt, PositiveInt, model_validator

from .common import ContractModel, NonBlank, NonBlankText, Timestamp
from .knowledge import UserContext
from .model_io import ModelOrigin
from .retrieval import Evidence


class ConversationTurn(ContractModel):
    role: Literal["user", "assistant"]
    content: NonBlankText


class QueryRequest(ContractModel):
    query_id: NonBlank
    query: NonBlank
    user_context: UserContext
    as_of: Timestamp
    conversation_history: tuple[ConversationTurn, ...] = ()


class ResponseStatus(StrEnum):
    ANSWERED = "answered"
    NEEDS_CLARIFICATION = "needs_clarification"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    NEEDS_CONFIRMATION = "needs_confirmation"
    ACCESS_DENIED = "access_denied"
    ERROR = "error"


class AgentStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    BLOCKED = "blocked"
    FAILED = "failed"


class EvidenceConflict(ContractModel):
    evidence_ids: tuple[NonBlank, NonBlank]
    description: NonBlank


class ToolCall(ContractModel):
    step_id: NonBlank
    tool_name: NonBlank
    succeeded: bool


class AgentState(ContractModel):
    request: QueryRequest
    resolved_projects: frozenset[NonBlank] = frozenset()
    intent: NonBlank | None = None
    evidence: tuple[Evidence, ...] = ()
    conflicts: tuple[EvidenceConflict, ...] = ()
    missing_information: tuple[NonBlank, ...] = ()
    step_count: NonNegativeInt = 0
    max_steps: PositiveInt
    tool_history: tuple[ToolCall, ...] = ()
    status: AgentStatus = AgentStatus.RUNNING

    @model_validator(mode="after")
    def validate_boundaries(self) -> Self:
        if self.step_count > self.max_steps:
            raise ValueError("step_count must not exceed max_steps")
        if not self.resolved_projects <= self.request.user_context.allowed_projects:
            raise ValueError("resolved_projects must be allowed by the server identity")
        if any(
            item.project_id is not None and item.project_id not in self.resolved_projects
            for item in self.evidence
        ):
            raise ValueError("evidence is outside resolved project scope")
        return self


class Citation(ContractModel):
    evidence_id: NonBlank
    source_uri: NonBlank


class AgentResponse(ContractModel):
    answer: NonBlank | None = None
    status: ResponseStatus
    citations: tuple[Citation, ...] = ()
    clarification_question: NonBlank | None = None
    confirmation_request_id: NonBlank | None = None
    trace_id: NonBlank
    model_origins: frozenset[ModelOrigin]
    metadata: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_status(self) -> Self:
        if self.status == ResponseStatus.ANSWERED and (self.answer is None or not self.citations):
            raise ValueError("answered responses require answer and citations")
        if (self.status == ResponseStatus.NEEDS_CLARIFICATION) != (
            self.clarification_question is not None
        ):
            raise ValueError("clarification_question is required exactly for needs_clarification")
        if (self.status == ResponseStatus.NEEDS_CONFIRMATION) != (
            self.confirmation_request_id is not None
        ):
            raise ValueError("confirmation_request_id is required exactly for needs_confirmation")
        if self.status in {ResponseStatus.ACCESS_DENIED, ResponseStatus.ERROR} and (
            self.answer is not None or self.citations
        ):
            raise ValueError("access_denied and error responses cannot expose answers or citations")
        return self
