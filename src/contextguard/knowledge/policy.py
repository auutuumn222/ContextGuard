"""Server-side project, role and evidence eligibility rules."""

from dataclasses import dataclass
from datetime import datetime

from contextguard.contracts import (
    AccessDenied,
    AuthorizedRetrievalRequest,
    EvidenceEligibility,
    KnowledgeRecord,
    KnowledgeRepository,
    KnowledgeStatus,
    RetrievalRequest,
    UserContext,
)

PROJECT_IDS = frozenset({"merchant_growth", "creator_marketing", "user_growth"})


@dataclass(frozen=True, slots=True)
class KnowledgeAccessRules:
    """Role registry and publisher settings supplied by the server."""

    roles: frozenset[str] = frozenset({"member", "admin"})
    project_publishers: frozenset[str] = frozenset({"admin"})
    global_publishers: frozenset[str] = frozenset({"admin"})
    projects: frozenset[str] = PROJECT_IDS

    def __post_init__(self) -> None:
        for field in ("roles", "project_publishers", "global_publishers", "projects"):
            values = frozenset(getattr(self, field))
            if any(not isinstance(value, str) or not value or value.strip() != value
                   for value in values):
                raise ValueError("registry names must be non-blank without surrounding spaces")
            object.__setattr__(self, field, values)
        if not (self.project_publishers | self.global_publishers) <= self.roles:
            raise ValueError("publisher roles must be registered")

    def authorize_projects(self, identity: UserContext, projects: frozenset[str]) -> None:
        if (
            not isinstance(identity, UserContext)
            or identity.role not in self.roles
            or not projects <= self.projects
            or not projects <= identity.allowed_projects
        ):
            raise AccessDenied("knowledge access denied")

    def authorize_write(self, identity: UserContext, record: KnowledgeRecord) -> None:
        project = record.project_id
        self.authorize_projects(identity, frozenset({project}) if project is not None else frozenset())
        publishers = self.global_publishers if project is None else self.project_publishers
        if identity.role not in publishers:
            raise AccessDenied("knowledge publication denied")

    def validate_roles(self, record: KnowledgeRecord) -> None:
        if not record.allowed_roles <= self.roles:
            raise ValueError("record ACL contains unregistered roles")


def is_effective(record: KnowledgeRecord, instant: datetime) -> bool:
    return record.effective_from <= instant and (
        record.effective_to is None or instant < record.effective_to
    )


def classify_evidence(
    record: KnowledgeRecord, *, as_of: datetime, include_history: bool, include_pending: bool
) -> EvidenceEligibility | None:
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("evidence classification requires an explicit timezone")
    if record.status == KnowledgeStatus.REVOKED or as_of < record.effective_from:
        return None
    effective = is_effective(record, as_of)
    if record.status == KnowledgeStatus.PENDING:
        return EvidenceEligibility.PENDING_BACKGROUND if include_pending and effective else None
    if include_history:
        if effective:
            return EvidenceEligibility.HISTORICAL_RULE
        return EvidenceEligibility.HISTORICAL_BACKGROUND
    if record.status == KnowledgeStatus.ACTIVE and effective:
        return EvidenceEligibility.CURRENT_RULE
    return None


class KnowledgePermissionPolicy:
    """Issue grants from a RetrievalRequest composed with authenticated server identity."""

    def __init__(
        self, repository: KnowledgeRepository, *, rules: KnowledgeAccessRules = KnowledgeAccessRules()
    ) -> None:
        self.repository = repository
        self.rules = rules

    def authorize(
        self, request: RetrievalRequest, *, request_id: str, snapshot_id: str
    ) -> AuthorizedRetrievalRequest:
        if not isinstance(request, RetrievalRequest):
            raise TypeError("a server-composed RetrievalRequest is required")
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValueError("request_id must be non-blank")
        identity = request.user_context
        projects = request.project_ids
        self.rules.authorize_projects(identity, projects)
        candidates = frozenset(
            record.knowledge_id for record in self.repository.list_records(snapshot_id=snapshot_id)
            if (record.project_id is None or record.project_id in projects)
            and identity.role in record.allowed_roles
            and record.status != KnowledgeStatus.REVOKED
        )
        return AuthorizedRetrievalRequest(
            request_id=request_id,
            query=request.query,
            project_ids=projects,
            candidate_knowledge_ids=candidates,
            knowledge_snapshot_id=snapshot_id,
            as_of=request.as_of,
            top_k=request.top_k,
            include_history=request.include_history,
            include_pending=request.include_pending,
        )
