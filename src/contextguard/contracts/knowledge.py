"""Versioned knowledge, caller identity and proposed corrections."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Self

from pydantic import NonNegativeInt, model_validator

from .common import ContractModel, NonBlank, NonBlankText, Timestamp


class KnowledgeScope(StrEnum):
    GLOBAL = "global"
    PROJECT = "project"


class KnowledgeStatus(StrEnum):
    ACTIVE = "active"
    PENDING = "pending"
    SUPERSEDED = "superseded"
    REVOKED = "revoked"


@dataclass(frozen=True, slots=True)
class KnowledgeChunk:
    knowledge_id: str
    chunk_id: str
    ordinal: int
    content: str


class KnowledgeRecord(ContractModel):
    knowledge_id: NonBlank
    document_id: NonBlank
    project_id: NonBlank | None
    scope: KnowledgeScope
    topic: NonBlank
    title: NonBlank
    content: NonBlankText
    version: NonBlank
    status: KnowledgeStatus
    effective_from: Timestamp
    effective_to: Timestamp | None = None
    source_type: NonBlank
    source_uri: NonBlank
    authority_level: NonNegativeInt
    allowed_roles: frozenset[NonBlank]
    supersedes: NonBlank | None = None
    created_at: Timestamp
    updated_at: Timestamp

    @model_validator(mode="after")
    def validate_version(self) -> Self:
        if (self.scope == KnowledgeScope.PROJECT) != (self.project_id is not None):
            raise ValueError("project_id must be supplied exactly for project scope")
        if self.effective_to is not None and self.effective_to <= self.effective_from:
            raise ValueError("effective_to must be later than effective_from")
        if self.status == KnowledgeStatus.SUPERSEDED and self.effective_to is None:
            raise ValueError("superseded versions require effective_to")
        if self.created_at > self.updated_at:
            raise ValueError("updated_at must not precede created_at")
        if self.supersedes == self.knowledge_id:
            raise ValueError("a version cannot supersede itself")
        return self


class UserContext(ContractModel):
    """Identity resolved by the service from authenticated credentials."""

    user_id: NonBlank
    role: NonBlank
    allowed_projects: frozenset[NonBlank]
    current_project: NonBlank | None = None
    session_id: NonBlank

    @model_validator(mode="after")
    def validate_current_project(self) -> Self:
        if self.current_project is not None and self.current_project not in self.allowed_projects:
            raise ValueError("current_project must be in allowed_projects")
        return self


class IngestionRequest(ContractModel):
    operation_id: NonBlank
    records: tuple[KnowledgeRecord, ...]
    user_context: UserContext


class IngestionResult(ContractModel):
    snapshot_id: NonBlank
    knowledge_ids: tuple[NonBlank, ...]


class FeedbackStatus(StrEnum):
    SUBMITTED = "submitted"
    IN_REVIEW = "in_review"
    APPROVED = "approved"
    REJECTED = "rejected"
    APPLIED = "applied"
    ROLLED_BACK = "rolled_back"


class FeedbackRecord(ContractModel):
    feedback_id: NonBlank
    submitted_by: NonBlank
    original_query_id: NonBlank
    original_trace_id: NonBlank
    project_id: NonBlank | None = None
    correction: NonBlank
    evidence_uris: tuple[NonBlank, ...] = ()
    status: FeedbackStatus
    owner_id: NonBlank | None = None
    reviewer_id: NonBlank | None = None
    reviewed_at: Timestamp | None = None
    review_note: NonBlank | None = None
    previous_knowledge_id: NonBlank | None = None
    proposed_knowledge_id: NonBlank | None = None
    applied_knowledge_id: NonBlank | None = None
    applied_snapshot_id: NonBlank | None = None
    created_at: Timestamp
    updated_at: Timestamp

    @model_validator(mode="after")
    def validate_workflow(self) -> Self:
        if self.created_at > self.updated_at:
            raise ValueError("updated_at must not precede created_at")
        if self.reviewed_at is not None and not self.created_at <= self.reviewed_at <= self.updated_at:
            raise ValueError("reviewed_at must be within the feedback lifetime")
        if self.status in {
            FeedbackStatus.APPROVED, FeedbackStatus.REJECTED,
            FeedbackStatus.APPLIED, FeedbackStatus.ROLLED_BACK,
        } and (self.reviewer_id is None or self.reviewed_at is None):
            raise ValueError("reviewed feedback requires reviewer_id and reviewed_at")
        if self.status in {FeedbackStatus.APPLIED, FeedbackStatus.ROLLED_BACK} and (
            self.applied_knowledge_id is None or self.applied_snapshot_id is None
        ):
            raise ValueError("applied feedback requires knowledge and snapshot IDs")
        return self
