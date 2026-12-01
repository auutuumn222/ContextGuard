"""Revalidate returned evidence against the immutable, authorized snapshot."""

from dataclasses import dataclass

from contextguard.contracts import (
    AccessDenied, AgentState, Evidence, EvidenceEligibility, KnowledgeRecord,
    RecordNotFound, SessionState, SnapshotIndexRepository,
)
from contextguard.knowledge import classify_evidence
from contextguard.retrieval.corpus import Chunk

FORMAL_SOURCES = frozenset({
    "handbook", "operations_rule", "product_spec", "project_plan", "revision_notice",
    "policy", "rule", "formal_rule",
})
RULES = {EvidenceEligibility.CURRENT_RULE, EvidenceEligibility.HISTORICAL_RULE}
HISTORY_INTENTS = frozenset({"history", "historical", "historical_rule", "version_history"})


@dataclass(frozen=True, slots=True)
class CheckedEvidence:
    evidence: Evidence
    record: KnowledgeRecord
    ordinal: int


def historical(state: AgentState) -> bool:
    return (state.intent or "").casefold() in HISTORY_INTENTS


def check_evidence(
    repository: SnapshotIndexRepository, formal_sources: frozenset[str],
    state: AgentState, session: SessionState,
) -> tuple[dict[str, CheckedEvidence], int, int]:
    identity = state.request.user_context
    if identity != session.identity or session.session_id != identity.session_id:
        raise AccessDenied("evidence session is not bound to the authenticated identity")
    confirmed = session.confirmed_project_ids
    if not confirmed and session.current_project:
        confirmed = frozenset({session.current_project})
    if not state.resolved_projects <= confirmed & identity.allowed_projects:
        raise AccessDenied("evidence projects are outside confirmed scope")

    snapshot = session.knowledge_snapshot_id
    records = {}
    chunks = {}
    visible = {}
    duplicate_ids = set()
    ineligible = duplicates = 0
    for item in state.evidence:
        key = item.knowledge_id
        if item.project_id is not None and item.project_id not in state.resolved_projects:
            continue
        if key not in records:
            try:
                records[key] = repository.get(key, snapshot_id=snapshot)
            except RecordNotFound:
                records[key] = None
        record = records[key]
        if record is None or record.knowledge_id != key or identity.role not in record.allowed_roles or (
            record.project_id is not None and record.project_id not in state.resolved_projects
        ):
            continue
        eligibility = classify_evidence(
            record, as_of=state.request.as_of, include_history=historical(state),
            include_pending=True,
        )
        if eligibility is None or eligibility != item.eligibility or (
            eligibility != EvidenceEligibility.PENDING_BACKGROUND
            and record.source_type.casefold() not in formal_sources
        ):
            ineligible += 1
            continue
        if (item.project_id, item.status, item.version, item.source_uri) != (
            record.project_id, record.status, record.version, record.source_uri,
        ):
            continue
        if key not in chunks:
            chunks[key] = {
                part.chunk_id: part for part in repository.list_chunks(key, snapshot_id=snapshot)
            }
        part = chunks[key].get(item.chunk_id)
        if part is None or part.knowledge_id != key or part.content != item.content:
            continue
        if Chunk(part.chunk_id, key, part.content).evidence_id != item.evidence_id:
            continue
        prior = visible.get(item.evidence_id)
        if prior is not None:
            duplicates += 1
            if prior.evidence.model_dump(exclude={"retrieval_score"}) != item.model_dump(
                exclude={"retrieval_score"}
            ):
                duplicate_ids.add(item.evidence_id)
            if prior.evidence.retrieval_score >= item.retrieval_score:
                continue
        visible[item.evidence_id] = CheckedEvidence(item, record, part.ordinal)
    for evidence_id in duplicate_ids:
        visible.pop(evidence_id, None)
    return visible, ineligible, duplicates
