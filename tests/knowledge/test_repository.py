import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from contextguard.contracts import (
    AccessDenied,
    BackendError,
    EvidenceEligibility,
    KnowledgeRecord,
    RecordNotFound,
    RetrievalRequest,
    UserContext,
    WriteConflict,
)
from contextguard.knowledge import KnowledgePermissionPolicy, SQLiteKnowledgeRepository

START = "2026-01-01T00:00:00Z"
CUTOVER = "2026-02-01T00:00:00Z"
LATER = "2026-03-01T00:00:00Z"
MERCHANT = "merchant_growth"
CREATOR = "creator_marketing"
USER = "user_growth"


def rule(key, **changes):
    fields = dict(
        knowledge_id=key, document_id=f"doc-{key}", scope="project", project_id=MERCHANT,
        allowed_roles=["member"], topic="refund", title="Refund rule", content="Allow refund",
        status="active", version="v1", effective_from=START, created_at=START,
        updated_at=START, source_type="manual", source_uri=f"https://example.test/{key}",
        authority_level=1,
    )
    return KnowledgeRecord.model_validate(fields | changes)


def modify(record, **changes):
    return KnowledgeRecord.model_validate(record.model_dump() | changes)


def request(projects=(MERCHANT,), allowed=(MERCHANT,), role="member", as_of=LATER, **options):
    who = UserContext(user_id="u1", role=role, allowed_projects=allowed, session_id="s1")
    return RetrievalRequest(query="refund", project_ids=projects, user_context=who,
                            as_of=as_of, top_k=5, **options)


@pytest.fixture
def repo(tmp_path):
    return SQLiteKnowledgeRepository(tmp_path / "knowledge.sqlite")


def apply(repo, *records, operation="publish", **options):
    return repo.apply(operation_id=operation, records=records, **options).snapshot_id


def evidence(repo, snapshot, proposed):
    grant = KnowledgePermissionPolicy(repo).authorize(proposed, request_id="request",
                                                     snapshot_id=snapshot)
    return {record.knowledge_id: eligibility
            for record, _, eligibility in repo.authorized_chunks(grant)}


def test_spaces_acl_and_cross_project_requests(repo):
    snap = apply(
        repo, rule("merchant"), rule("creator", project_id=CREATOR),
        rule("user-growth", project_id=USER), rule("global", scope="global", project_id=None),
        rule("admin-global", scope="global", project_id=None, allowed_roles=["admin"]),
        rule("admin-merchant", allowed_roles=["admin"]), rule("private", allowed_roles=[]),
    )
    policy = KnowledgePermissionPolicy(repo)
    grant = policy.authorize(request(), request_id="request", snapshot_id=snap)
    assert grant.candidate_knowledge_ids == {"merchant", "global"}
    assert set(evidence(repo, snap, request())) == {"merchant", "global"}
    assert set(evidence(repo, snap, request(projects=()))) == {"global"}
    assert set(evidence(repo, snap, request(role="admin"))) == {"admin-merchant", "admin-global"}
    assert set(evidence(repo, snap, request(
        projects=(MERCHANT, CREATOR), allowed=(MERCHANT, CREATOR, USER),
    ))) == {"merchant", "creator", "global"}
    assert {record.knowledge_id for record in repo.query_records(
        space=CREATOR, topic="refund", snapshot_id=snap,
    )} == {"creator"}
    assert repo.query_records(space=CREATOR, topic="billing", snapshot_id=snap) == ()
    for proposal in (
        request(projects=(MERCHANT, CREATOR)), request(role="owner"),
        request(projects=("invented",), allowed=("invented",)),
    ):
        with pytest.raises(AccessDenied):
            evidence(repo, snap, proposal)
    with pytest.raises(TypeError):
        KnowledgePermissionPolicy(repo).authorize(
            {"query": "refund", "user_context": {"role": "admin"}},
            request_id="request", snapshot_id=snap,
        )
    with pytest.raises(TypeError):
        repo.authorized_chunks({"candidate_knowledge_ids": ["private"]})


def test_scheduled_future_and_pending_never_support_current_answer(repo):
    snap = apply(
        repo, rule("active"), rule("future", effective_from=LATER),
        rule("pending", status="pending"), rule("future-pending", status="pending", effective_from=LATER),
        rule("ended-pending", status="pending", effective_to=CUTOVER),
    )
    assert evidence(repo, snap, request(as_of=CUTOVER)) == {
        "active": EvidenceEligibility.CURRENT_RULE,
    }
    assert evidence(repo, snap, request(as_of=CUTOVER, include_pending=True)) == {
        "active": EvidenceEligibility.CURRENT_RULE,
        "pending": EvidenceEligibility.PENDING_BACKGROUND,
    }
    assert evidence(repo, snap, request(as_of=CUTOVER, include_history=True)) == {
        "active": EvidenceEligibility.HISTORICAL_RULE,
    }
    assert set(evidence(repo, snap, request(as_of=LATER))) == {"active", "future"}
    with pytest.raises(ValueError):
        repo.list_effective(snapshot_id=snap, as_of="2026-03-01T00:00:00")


def test_replacement_and_pinned_history(repo):
    old = rule("old")
    first = apply(repo, old)
    new = rule("new", document_id=old.document_id, supersedes=old.knowledge_id, version="v2",
               effective_from=CUTOVER, created_at=CUTOVER, updated_at=CUTOVER)
    latest = apply(repo, new, operation="replace", expected_snapshot_id=first)
    assert repo.get("old", snapshot_id=first) == old
    assert repo.get("old", snapshot_id=latest).status == "superseded"
    assert [record.knowledge_id for record in repo.version_history("new", snapshot_id=latest)] == [
        "old", "new",
    ]
    assert [record.knowledge_id for record in repo.list_effective(
        snapshot_id=latest, as_of=CUTOVER
    )] == ["new"]
    assert [record.knowledge_id for record in repo.list_effective(
        snapshot_id=latest, as_of=START, include_history=True,
    )] == ["old"]
    assert evidence(repo, latest, request(as_of=START, include_history=True)) == {
        "old": EvidenceEligibility.HISTORICAL_RULE,
    }
    assert evidence(repo, latest, request(as_of=CUTOVER, include_history=True)) == {
        "old": EvidenceEligibility.HISTORICAL_BACKGROUND, "new": EvidenceEligibility.HISTORICAL_RULE,
    }
    assert evidence(repo, first, request(as_of=CUTOVER)) == {
        "old": EvidenceEligibility.CURRENT_RULE,
    }


def test_scheduled_replacement_retains_current_predecessor_until_cutover(repo):
    old = rule("old")
    first = apply(repo, old)
    future = rule("future", document_id=old.document_id, version="v2", supersedes="old",
                  effective_from=LATER, created_at=CUTOVER, updated_at=CUTOVER)
    latest = apply(repo, future, operation="schedule")
    assert set(evidence(repo, latest, request(as_of=CUTOVER))) == {"old"}
    assert set(evidence(repo, latest, request(as_of=LATER))) == {"future"}
    previous = repo.get("old", snapshot_id=latest)
    assert previous.status == "active"
    assert previous.effective_to == future.effective_from
    finalized = modify(previous, status="superseded", updated_at=LATER)
    closed = apply(repo, finalized, operation="finalize", expected_snapshot_id=latest)
    assert repo.get("old", snapshot_id=closed).status == "superseded"
    with pytest.raises(WriteConflict):
        apply(repo, modify(old, status="revoked", updated_at=LATER), operation="stale",
              expected_snapshot_id=first)


def test_revocation_removes_all_temporal_evidence_in_new_snapshot(repo):
    old = rule("old")
    base = apply(repo, old)
    revoked = modify(old, status="revoked", updated_at=CUTOVER)
    latest = apply(repo, revoked, operation="revoke", expected_snapshot_id=base)
    assert evidence(repo, latest, request(as_of=START, include_history=True, include_pending=True)) == {}
    assert repo.get("old", snapshot_id=latest).status == "revoked"
    with pytest.raises(RecordNotFound):
        repo.list_chunks("old", snapshot_id=latest)
    assert evidence(repo, base, request(as_of=START, include_history=True)) == {
        "old": EvidenceEligibility.HISTORICAL_RULE,
    }


def test_conflicting_independent_rules_remain_eligible(repo):
    snap = apply(repo, rule("allow"), rule("deny", content="Deny refund", authority_level=10))
    grant = KnowledgePermissionPolicy(repo).authorize(request(), request_id="conflict",
                                                     snapshot_id=snap)
    assert grant.candidate_knowledge_ids == frozenset({"allow", "deny"})
    assert {chunk.content for _, chunk, _ in repo.authorized_chunks(grant)} == {
        "Allow refund", "Deny refund",
    }


@pytest.mark.parametrize("case", ["missing", "cycle", "scope", "document", "branch", "label",
                                  "overlap", "pending_predecessor"])
def test_invalid_version_chains(repo, case):
    base = repo.latest_snapshot_id()
    ancestor = rule("v1", document_id="chain")
    replacement = rule("v2", document_id="chain", supersedes="v1", version="v2",
                       effective_from=CUTOVER, updated_at=CUTOVER)
    cases = {
        "missing": [replacement],
        "cycle": [modify(ancestor, supersedes="v2", status="revoked"),
                  modify(replacement, status="revoked")],
        "scope": [ancestor, modify(replacement, project_id=USER)],
        "document": [ancestor, modify(replacement, document_id="other")],
        "branch": [ancestor, replacement, modify(replacement, knowledge_id="v3", version="v3")],
        "label": [ancestor, modify(replacement, version="v1")],
        "overlap": [modify(ancestor, status="superseded", effective_to=LATER), replacement],
        "pending_predecessor": [modify(ancestor, status="pending"), replacement],
    }
    with pytest.raises(WriteConflict):
        apply(repo, *cases[case])
    assert repo.list_snapshots() == (base,)
    assert repo.list_records(snapshot_id=base) == ()


def test_atomic_interval_edit_and_immutable_content(repo):
    old = rule("old")
    base = apply(repo, old)
    with pytest.raises(WriteConflict):
        apply(repo, modify(old, content="Overwrite", updated_at=LATER), operation="edit")
    good = modify(old, effective_to=CUTOVER, updated_at=LATER)
    latest = apply(repo, good, operation="edit", expected_snapshot_id=base)
    assert apply(repo, good, operation="edit", expected_snapshot_id=base) == latest
    assert repo.get("old", snapshot_id=base).effective_to is None
    assert repo.get("old", snapshot_id=latest) == good
    assert repo.list_effective(snapshot_id=latest, as_of=CUTOVER) == ()


def test_sqlite_failure_rolls_back_snapshot_changes_chunks_and_operation(repo):
    old = rule("old")
    base = apply(repo, old)
    initial_snapshots = repo.list_snapshots()
    new = rule("new", document_id=old.document_id, supersedes="old", version="v2",
               effective_from=CUTOVER, updated_at=CUTOVER, content="New contents")
    with sqlite3.connect(repo.path) as connection:
        connection.execute("""
            CREATE TRIGGER fail_operation BEFORE INSERT ON operations
            WHEN NEW.operation_id = 'replace'
            BEGIN SELECT RAISE(ABORT, 'injected failure'); END
        """)
    with pytest.raises(BackendError):
        apply(repo, new, operation="replace")
    assert repo.list_snapshots() == initial_snapshots
    assert repo.get("old", snapshot_id=base) == old
    with pytest.raises(RecordNotFound):
        repo.get("new", snapshot_id=base)
    with sqlite3.connect(repo.path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM contents").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM knowledge_revisions").fetchone()[0] == 1
        connection.execute("DROP TRIGGER fail_operation")
    latest = apply(repo, new, operation="replace")
    assert apply(repo, new, operation="replace") == latest


def test_concurrent_identical_operation_has_one_publication(repo):
    record = rule("old")

    def publish(_):
        return apply(repo, record)

    with ThreadPoolExecutor(max_workers=4) as workers:
        results = tuple(workers.map(publish, range(8)))
    assert len(set(results)) == 1
    assert len(repo.list_snapshots()) == 2


def test_unknown_snapshot_and_id_are_not_found(repo):
    with pytest.raises(RecordNotFound):
        repo.list_records(snapshot_id="unknown")
    with pytest.raises(RecordNotFound):
        repo.get("unknown", snapshot_id=repo.latest_snapshot_id())
