"""Project and role ACL checks on a trusted repository snapshot."""

from datetime import datetime

from contextguard.contracts import (
    AccessDenied, AuthorizedRetrievalRequest, BackendError, EvidenceEligibility, KnowledgeRecord,
    KnowledgeRepository, KnowledgeStatus, RetrievalRequest,
)

from contextguard.knowledge import classify_evidence

from .corpus import SnapshotCorpus


class RepositoryPermissionPolicy:
    def __init__(self, repository: KnowledgeRepository) -> None:
        self._repository = repository

    def authorize(
        self, request: RetrievalRequest, *, request_id: str, snapshot_id: str,
    ) -> AuthorizedRetrievalRequest:
        if not request.project_ids <= request.user_context.allowed_projects:
            raise AccessDenied("Requested project scope is not authorized")
        records = self._repository.list_records(snapshot_id=snapshot_id)
        candidates = frozenset(
            record.knowledge_id
            for record in records
            if request.user_context.role in record.allowed_roles
            and (record.project_id is None or record.project_id in request.project_ids)
        )
        return AuthorizedRetrievalRequest(
            request_id=request_id, query=request.query, project_ids=request.project_ids,
            candidate_knowledge_ids=candidates, knowledge_snapshot_id=snapshot_id,
            as_of=request.as_of, top_k=request.top_k, include_history=request.include_history,
            include_pending=request.include_pending,
        )


def granted_records(
    corpus: SnapshotCorpus, grant: AuthorizedRetrievalRequest,
) -> dict[str, KnowledgeRecord]:
    if grant.knowledge_snapshot_id != corpus.snapshot_id:
        raise BackendError("Retrieval grant and corpus snapshots differ")
    result = {}
    for key in sorted(grant.candidate_knowledge_ids):
        record = corpus.records.get(key)
        if record is None or (
            record.project_id is not None and record.project_id not in grant.project_ids
        ):
            raise BackendError("Retrieval grant and corpus candidates differ")
        result[key] = record
    return result


def classify(
    record: KnowledgeRecord, *, as_of: datetime, include_history: bool, include_pending: bool,
) -> tuple[EvidenceEligibility | None, str | None]:
    eligibility = classify_evidence(
        record, as_of=as_of, include_history=include_history, include_pending=include_pending,
    )
    if eligibility is not None:
        return eligibility, None
    if record.status == KnowledgeStatus.REVOKED:
        return None, "revoked"
    if record.effective_from > as_of:
        return None, "outside_effective_interval"
    if record.status == KnowledgeStatus.PENDING and not include_pending:
        return None, "pending_disabled"
    if record.status == KnowledgeStatus.SUPERSEDED:
        return None, "history_disabled"
    return None, "outside_effective_interval"
