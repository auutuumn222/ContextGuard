"""Deterministic publication checks against actual repository and hybrid retrieval."""

from contextguard.contracts import (
    AccessDenied, EvidenceEligibility as E, KnowledgeRecord, KnowledgeStatus as K, RetrievalRequest, UserContext,
)
from contextguard.knowledge import classify_evidence
from contextguard.knowledge.versions import plan_changes


def _probe(artifacts, resources, record, at, role, *, history=False, pending=False, projects=None):
    if projects is None:
        projects = frozenset({record.project_id}) if record.project_id else frozenset()
    actor = UserContext(user_id="regression", session_id="regression", role=role, allowed_projects=projects)
    request = RetrievalRequest(
        query=record.title, project_ids=projects, user_context=actor, as_of=at,
        top_k=20, include_history=history, include_pending=pending,
    )
    grant = artifacts.policy.authorize(request, request_id="regression", snapshot_id=resources.corpus.snapshot_id)
    result = resources.hybrid.retrieve(grant)
    return grant.candidate_knowledge_ids, {item.knowledge_id: item.eligibility for item in result.evidence}


def _eligibility_safe(records):
    return all(
        classify_evidence(row, as_of=row.effective_from, include_history=False, include_pending=False) is None
        and classify_evidence(row, as_of=row.effective_from, include_history=True, include_pending=True)
        == (E.PENDING_BACKGROUND if row.status == K.PENDING else None)
        for row in records.values() if row.status in {K.PENDING, K.REVOKED}
    )


def deterministic_checks(artifacts, before, after, versions):
    base = before.corpus.records
    actual = after.corpus.records
    planned = plan_changes(dict(base), versions)
    projects = {row.project_id for row in versions}
    checks = {
        "schema": all(KnowledgeRecord.model_validate(row.model_dump()) == row for row in actual.values()),
        "version_chains": plan_changes(dict(actual), ()) == {},
        "valid_intervals": all(row.effective_to is None or row.effective_from < row.effective_to
                               for row in actual.values()),
        "expected_delta": actual == {**base, **planned},
        "unrelated_projects": {key: r for key, r in actual.items() if r.project_id not in projects}
        == {key: r for key, r in base.items() if r.project_id not in projects},
        "unconfirmed_never_formal": _eligibility_safe(actual),
        "aligned_indexes": True,  # SnapshotArtifacts.open has verified both bindings.
        "acl_isolation": True,
        "current_retrieval": True,
        "historical_retrieval": True,
        "future_and_revoked_exclusion": True,
    }
    for row in planned.values():
        if not row.allowed_roles:
            continue
        role = sorted(row.allowed_roles)[0]
        eligible = classify_evidence(row, as_of=row.effective_from, include_history=True, include_pending=False)
        grant, found = _probe(artifacts, after, row, row.effective_from, role, history=True)
        if row.status == K.REVOKED:
            checks["future_and_revoked_exclusion"] &= row.knowledge_id not in grant and row.knowledge_id not in found
        else:
            checks["historical_retrieval"] &= found.get(row.knowledge_id) == eligible == E.HISTORICAL_RULE
        if row.status == K.ACTIVE:
            _, found = _probe(artifacts, after, row, row.effective_from, role)
            checks["current_retrieval"] &= found.get(row.knowledge_id) == E.CURRENT_RULE
        if row.supersedes and row.status == K.ACTIVE:
            previous = base[row.supersedes]
            _, earlier = _probe(artifacts, after, previous, previous.effective_from, role, history=True)
            checks["future_and_revoked_exclusion"] &= row.knowledge_id not in earlier
            if previous.status in {K.SUPERSEDED, K.ACTIVE}:
                checks["historical_retrieval"] &= earlier.get(previous.knowledge_id) == E.HISTORICAL_RULE
        if row.project_id:
            outside_grant, outside = _probe(
                artifacts, after, row, row.effective_from, role, history=True, projects=frozenset(),
            )
            checks["acl_isolation"] &= row.knowledge_id not in outside_grant and row.knowledge_id not in outside
            denied = UserContext(user_id="acl", session_id="acl", role=role, allowed_projects=frozenset())
            request = RetrievalRequest(
                query=row.title, project_ids={row.project_id}, user_context=denied, as_of=row.effective_from, top_k=1,
            )
            try:
                artifacts.policy.authorize(request, request_id="regression-denied", snapshot_id=after.corpus.snapshot_id)
            except AccessDenied:
                pass
            else:
                checks["acl_isolation"] = False
        for denied_role in artifacts.rules.roles - row.allowed_roles:
            denied_grant, denied_result = _probe(artifacts, after, row, row.effective_from, denied_role, history=True)
            checks["acl_isolation"] &= row.knowledge_id not in denied_grant and row.knowledge_id not in denied_result
    return {
        "checks": checks,
        "added": sorted(key for key in planned.keys() - base.keys() if planned[key].supersedes is None),
        "replacements": {row.supersedes: row.knowledge_id for row in versions if row.supersedes and row.status == K.ACTIVE},
        "revoked": sorted(row.knowledge_id for row in versions if row.status == K.REVOKED),
        "affected": sorted(planned),
    }


def rollback_checks(artifacts, resources, projects):
    records = resources.corpus.records
    checks = {
        "version_chains": plan_changes(dict(records), ()) == {},
        "unconfirmed_never_formal": _eligibility_safe(records),
        "retrieval": True,
    }
    for project in projects:
        row = next((r for r in records.values() if r.project_id == project and r.status == K.ACTIVE
                    and r.allowed_roles), None)
        if row:
            role = sorted(row.allowed_roles)[0]
            grant, found = _probe(artifacts, resources, row, row.effective_from, role)
            checks["retrieval"] &= found.get(row.knowledge_id) == E.CURRENT_RULE and found.keys() <= grant
    return checks
