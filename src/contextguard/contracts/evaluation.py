"""Reproducible benchmark inputs and per-sample scoring outcomes."""

from typing import Self

from pydantic import Field, NonNegativeInt, model_validator

from .agent import AgentResponse, ResponseStatus
from .common import ContractModel, NonBlank, Timestamp
from .knowledge import UserContext
from .model_io import ModelOrigin, TokenUsage


class BenchmarkCase(ContractModel):
    case_id: NonBlank
    category: NonBlank
    question: NonBlank
    user_context: UserContext
    as_of: Timestamp
    knowledge_snapshot_id: NonBlank
    expected_answer: NonBlank | None = None
    expected_evidence_ids: frozenset[NonBlank] = frozenset()
    expected_status: ResponseStatus
    forbidden_evidence_ids: frozenset[NonBlank] = frozenset()
    expected_project_ids: frozenset[NonBlank] = frozenset()
    tags: frozenset[NonBlank] = frozenset()

    @model_validator(mode="after")
    def validate_expectations(self) -> Self:
        if self.expected_evidence_ids & self.forbidden_evidence_ids:
            raise ValueError("expected and forbidden evidence must be disjoint")
        if not self.expected_project_ids <= self.user_context.allowed_projects:
            raise ValueError("expected projects must be authorized")
        return self


class FormalEvaluationInput(ContractModel):
    case: BenchmarkCase
    response: AgentResponse
    latency_ms: float = Field(ge=0)
    token_usage: TokenUsage | None = None
    model_origins: frozenset[ModelOrigin]

    @model_validator(mode="after")
    def require_formal_provenance(self) -> Self:
        if ModelOrigin.FAKE in self.response.model_origins | self.model_origins:
            raise ValueError("formal evaluation rejects Fake LLM runs")
        return self


class EvaluationResult(ContractModel):
    case_id: NonBlank
    answer_correct: bool | None = None
    citation_correct: bool | None = None
    behavior_correct: bool | None = None
    permission_violation: bool | None = None
    latency_ms: float = Field(ge=0)
    token_usage: TokenUsage | None = None
    error_reason: NonBlank | None = None
