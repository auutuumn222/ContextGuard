"""Dependencies shared by the agent runtime and evidence engine."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, Self

from pydantic import Field, JsonValue, NonNegativeInt, PositiveInt, model_validator

from .agent import AgentResponse, AgentState, ConversationTurn, EvidenceConflict, QueryRequest
from .common import ContractModel, NonBlank
from .knowledge import UserContext
from .retrieval import Evidence, EvidenceEligibility


class AgentAction(StrEnum):
    RESOLVE_PROJECT = "resolve_project"
    SEARCH_KNOWLEDGE = "search_knowledge"
    GET_VERSION_HISTORY = "get_version_history"
    RETRIEVE_ADDITIONAL_EVIDENCE = "retrieve_additional_evidence"
    ASSESS_EVIDENCE = "assess_evidence"
    ASK_CLARIFICATION = "ask_clarification"
    REQUEST_CONFIRMATION = "request_confirmation"
    GENERATE_ANSWER = "generate_answer"
    FINISH = "finish"


class ActionDecision(ContractModel):
    """Untrusted proposal from tool calling or a validated model JSON response."""

    action: AgentAction
    arguments: dict[str, JsonValue] = Field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AuthorizedAgentAction:
    """Internal policy decision for one query, session, snapshot and step."""

    action: AgentAction
    query_id: str
    session_id: str
    step_number: int
    project_ids: frozenset[str]
    knowledge_snapshot_id: str
    # Allowlisted scalar arguments checked and copied by the action policy.
    arguments: tuple[tuple[str, str | int | bool | None], ...] = ()


class ToolErrorCode(StrEnum):
    ACCESS_DENIED = "access_denied"
    INVALID_ARGUMENTS = "invalid_arguments"
    NOT_FOUND = "not_found"
    TIMEOUT = "timeout"
    BACKEND = "backend"


class ToolResult(ContractModel):
    tool_name: NonBlank
    success: bool
    structured_output: dict[str, JsonValue] = Field(default_factory=dict)
    error: ToolErrorCode | None = None
    duration_ms: float = Field(ge=0)
    evidence_ids: tuple[NonBlank, ...] = ()

    @model_validator(mode="after")
    def validate_outcome(self) -> Self:
        if self.success == (self.error is not None):
            raise ValueError("tool errors are required exactly for unsuccessful calls")
        if not self.success and (self.evidence_ids or self.structured_output):
            raise ValueError("failed tools cannot expose partial output")
        return self


class EvidenceAssessment(ContractModel):
    sufficient: bool
    eligible_evidence_ids: frozenset[NonBlank] = frozenset()
    conflicting_evidence_ids: frozenset[NonBlank] = frozenset()
    missing_information: tuple[NonBlank, ...] = ()
    uncertainty_reason: NonBlank | None = None
    recommended_action: AgentAction

    @model_validator(mode="after")
    def validate_sufficiency(self) -> Self:
        if self.sufficient and (
            not self.eligible_evidence_ids or self.conflicting_evidence_ids or self.missing_information
        ):
            raise ValueError("sufficient evidence requires support without unresolved conflicts or gaps")
        return self


class ContextTokenBudget(ContractModel):
    max_input_tokens: PositiveInt
    estimated_input_tokens: NonNegativeInt
    reserved_output_tokens: NonNegativeInt = 0

    @model_validator(mode="after")
    def validate_budget(self) -> Self:
        if self.estimated_input_tokens > self.max_input_tokens:
            raise ValueError("estimated context exceeds the input budget")
        return self


class ContextPackage(ContractModel):
    system_instructions: NonBlank
    session_summary: NonBlank | None = None
    active_evidence: tuple[Evidence, ...] = ()
    historical_evidence: tuple[Evidence, ...] = ()
    pending_evidence: tuple[Evidence, ...] = ()
    conflict_summary: tuple[EvidenceConflict, ...] = ()
    available_tools: frozenset[AgentAction] = frozenset()
    user_query: NonBlank
    token_budget: ContextTokenBudget

    @model_validator(mode="after")
    def validate_evidence_buckets(self) -> Self:
        groups = (
            (self.active_evidence, {EvidenceEligibility.CURRENT_RULE}),
            (self.historical_evidence, {
                EvidenceEligibility.HISTORICAL_RULE, EvidenceEligibility.HISTORICAL_BACKGROUND,
            }),
            (self.pending_evidence, {EvidenceEligibility.PENDING_BACKGROUND}),
        )
        ids = set()
        for evidence, permitted in groups:
            for item in evidence:
                if item.eligibility not in permitted or item.evidence_id in ids:
                    raise ValueError("context evidence must be unique and in its eligibility bucket")
                ids.add(item.evidence_id)
        return self


class ClarificationState(ContractModel):
    question: NonBlank
    missing_information: tuple[NonBlank, ...] = ()
    attempts: PositiveInt


class SessionState(ContractModel):
    identity: UserContext
    session_id: NonBlank
    current_project: NonBlank | None = None
    confirmed_project_ids: frozenset[NonBlank] = frozenset()
    conversation_history: tuple[ConversationTurn, ...] = ()
    clarification: ClarificationState | None = None
    knowledge_snapshot_id: NonBlank

    @model_validator(mode="after")
    def validate_binding(self) -> Self:
        if self.session_id != self.identity.session_id:
            raise ValueError("session ID must match authenticated identity")
        if self.current_project != self.identity.current_project:
            raise ValueError("session project must match the server-bound current project")
        if not self.confirmed_project_ids <= self.identity.allowed_projects:
            raise ValueError("confirmed project scope exceeds the authenticated scope")
        return self


class VerificationStatus(StrEnum):
    VERIFIED = "verified"
    NEEDS_REPAIR = "needs_repair"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


class AnswerVerification(ContractModel):
    status: VerificationStatus
    citations_valid: bool
    evidence_eligible: bool
    unsupported_claims: tuple[NonBlank, ...] = ()
    conflicting_claims: tuple[NonBlank, ...] = ()
    repair_recommendation: NonBlank | None = None

    @model_validator(mode="after")
    def validate_verified(self) -> Self:
        if self.status == VerificationStatus.VERIFIED and (
            not self.citations_valid or not self.evidence_eligible or self.unsupported_claims
            or self.conflicting_claims
        ):
            raise ValueError("verified answers require eligible support for all claims")
        return self


class ActionPolicy(Protocol):
    def authorize(
        self, decision: ActionDecision, *, state: AgentState, session: SessionState,
    ) -> AuthorizedAgentAction:
        """Check identity, arguments, scope, state and next step; raise AccessDenied/ValueError."""
        ...


class ToolExecutor(Protocol):
    def execute(
        self, action: AuthorizedAgentAction, *, state: AgentState, session: SessionState,
    ) -> ToolResult:
        """Execute a bound action; invalid bindings raise AccessDenied. Tool failures return codes."""
        ...


class SessionStore(Protocol):
    def get(self, identity: UserContext) -> SessionState | None:
        """Load the caller's session; different owner or stale privileges raise AccessDenied."""
        ...

    def save(self, state: SessionState, *, previous: SessionState | None) -> None:
        """Compare-and-set the same caller's session or raise WriteConflict/BackendError."""
        ...


class EvidenceEngine(Protocol):
    def assess(self, *, state: AgentState, session: SessionState) -> EvidenceAssessment:
        """Assess authorized evidence; gaps and uncertainty are returned as values."""
        ...

    def build_context(
        self, *, state: AgentState, session: SessionState, assessment: EvidenceAssessment,
        available_tools: frozenset[AgentAction], budget: ContextTokenBudget,
    ) -> ContextPackage:
        """Assemble bounded context; invalid bindings raise AccessDenied or ValueError."""
        ...

    def verify(self, *, response: AgentResponse, context: ContextPackage) -> AnswerVerification:
        """Verify against evidence visible in the package; infrastructure failure raises BackendError."""
        ...


class RuntimePlanner(Protocol):
    def propose(
        self, *, state: AgentState, context: ContextPackage,
    ) -> ActionDecision:
        """Propose a validated action from visible context. Model failures raise ModelError."""
        ...


class AgentRuntime(Protocol):
    def run_in_session(self, request: QueryRequest, *, session: SessionState) -> AgentResponse:
        """Use an injected EvidenceEngine, enforce steps and surface safe final outcomes."""
        ...
