"""Untrusted retrieval proposals and server-approved candidate scopes."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Self

from pydantic import NonNegativeInt, PositiveInt, model_validator

from .common import ContractModel, NonBlank, NonBlankText, Timestamp
from .knowledge import KnowledgeStatus, UserContext


class RetrievalRequest(ContractModel):
    query: NonBlank
    project_ids: frozenset[NonBlank]
    user_context: UserContext
    as_of: Timestamp
    top_k: PositiveInt
    include_history: bool = False
    include_pending: bool = False


@dataclass(frozen=True, slots=True)
class AuthorizedRetrievalRequest:
    """In-process grant issued only by the trusted PermissionPolicy implementation."""

    request_id: NonBlank
    query: NonBlank
    project_ids: frozenset[NonBlank]
    candidate_knowledge_ids: frozenset[NonBlank]
    knowledge_snapshot_id: NonBlank
    as_of: Timestamp
    top_k: PositiveInt
    include_history: bool
    include_pending: bool


class EvidenceEligibility(StrEnum):
    CURRENT_RULE = "current_rule"
    HISTORICAL_RULE = "historical_rule"
    HISTORICAL_BACKGROUND = "historical_background"
    PENDING_BACKGROUND = "pending_background"


class Evidence(ContractModel):
    evidence_id: NonBlank
    knowledge_id: NonBlank
    chunk_id: NonBlank
    content: NonBlankText
    project_id: NonBlank | None
    version: NonBlank
    status: KnowledgeStatus
    source_uri: NonBlank
    retrieval_score: float
    eligibility: EvidenceEligibility

    @model_validator(mode="after")
    def validate_eligibility(self) -> Self:
        valid = {
            KnowledgeStatus.ACTIVE: {
                EvidenceEligibility.CURRENT_RULE, EvidenceEligibility.HISTORICAL_RULE,
                EvidenceEligibility.HISTORICAL_BACKGROUND,
            },
            KnowledgeStatus.SUPERSEDED: {
                EvidenceEligibility.HISTORICAL_RULE, EvidenceEligibility.HISTORICAL_BACKGROUND,
            },
            KnowledgeStatus.PENDING: {EvidenceEligibility.PENDING_BACKGROUND},
            KnowledgeStatus.REVOKED: set(),
        }
        if self.eligibility not in valid[self.status]:
            raise ValueError("evidence status is incompatible with eligibility")
        return self


class ExcludedSummary(ContractModel):
    """Counts for authorized candidates only. Permission exclusions stay private."""

    outside_effective_interval: NonNegativeInt = 0
    history_disabled: NonNegativeInt = 0
    pending_disabled: NonNegativeInt = 0
    revoked: NonNegativeInt = 0


class RetrievalMetadata(ContractModel):
    knowledge_snapshot_id: NonBlank
    strategy: NonBlank
    duration_ms: NonNegativeInt | None = None


class RetrievalResult(ContractModel):
    request_id: NonBlank
    evidence: tuple[Evidence, ...] = ()
    excluded_summary: ExcludedSummary = ExcludedSummary()
    retrieval_metadata: RetrievalMetadata
