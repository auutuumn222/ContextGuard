from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pytest

from contextguard.contracts import (
    AccessDenied, AgentResponse, BackendError, FeedbackRecord, KnowledgeRecord, ModelError, ModelErrorCode,
    ModelOrigin, QueryRequest,
    RecordNotFound, RetrievalRequest, UserContext, WriteConflict,
)
from contextguard.feedback.artifacts import SnapshotArtifacts
from contextguard.feedback.feedback import FeedbackKind
from contextguard.feedback.service import GovernancePermissions, SQLiteGovernance
from contextguard.harness.session import PendingConfirmation
from contextguard.knowledge import KnowledgeAccessRules


START = datetime(2026, 1, 1, tzinfo=UTC)
SWITCH = START + timedelta(days=3)
AT = SWITCH + timedelta(days=1)


class TestEmbedding:
    __test__ = False
    model_name = "test"
    dimension = 2
    fingerprint = "test-cpu"
    origin = ModelOrigin.FAKE

    def embed(self, texts):
        return [self.embed_query(text) for text in texts]

    def embed_query(self, text):
        return (0.1, 1.0) if "coupons" in text else (1.0, 0.1)


def actor(role="member", project="merchant_growth", *, user=None):
    return UserContext(user_id=user or role, role=role, session_id=f"session-{role}",
                       current_project=project, allowed_projects={project})


def record(key="old", *, project="merchant_growth", role="member", **changes):
    return KnowledgeRecord.model_validate({
        "knowledge_id": key, "document_id": f"{project}-rule", "project_id": project, "scope": "project",
        "topic": "coupons", "title": "coupons", "content": "coupons are 10 credits", "version": key,
        "status": "active", "source_type": "manual", "source_uri": f"source/{key}",
        "authority_level": 1, "allowed_roles": {role, "reviewer"},
        "effective_from": START, "created_at": START, "updated_at": START, **changes,
    })


@pytest.fixture
def setup(tmp_path):
    rules = KnowledgeAccessRules(
        projects={"merchant_growth", "user_growth"}, roles={"member", "reviewer", "publisher"},
        project_publishers={"publisher"}, global_publishers=set(),
    )
    artifacts = SnapshotArtifacts(tmp_path, rules, TestEmbedding())
    governance = SQLiteGovernance(
        tmp_path, artifacts, GovernancePermissions(frozenset({"reviewer"}), frozenset({"publisher"})),
        require_agent_regression=False,
    )
    governance.initialize("initial", (
        record(),
        record("unrelated", project="user_growth"),
        record("pending", document_id="pending", status="pending"),
    ))
    return governance


def query(service, user, *, at=AT, history=False):
    with service.open_active() as (snapshot, resources):
        request = RetrievalRequest(query="coupons", user_context=user, project_ids={user.current_project},
                                   as_of=at, include_history=history, top_k=12)
        grant = service.artifacts.policy.authorize(request, request_id="search", snapshot_id=snapshot)
        return resources[snapshot].hybrid.retrieve(grant).evidence


def feedback(service, *, trace="trace", correction="the authorized amount was updated", status="answered"):
    user = actor()
    source = next(e for e in query(service, user) if e.knowledge_id == "old")
    req = QueryRequest(query_id=f"q-{trace}", query="coupons?", user_context=user, as_of=AT)
    response = AgentResponse(
        trace_id=trace, answer="10 credits", citations=[{"evidence_id": source.evidence_id,
                                                       "source_uri": source.source_uri}],
        status=status, model_origins={"fake"}, metadata={"resolved_project_ids": ["merchant_growth"]},
        confirmation_request_id=f"confirm-{trace}" if status == "needs_confirmation" else None,
    )
    service.register_turn(req, response, snapshot_id="initial", evidence_ids={source.evidence_id})
    now = datetime.now(UTC)
    return FeedbackRecord(
        feedback_id=f"feedback-{trace}", submitted_by=user.user_id, original_query_id=req.query_id,
        original_trace_id=trace, project_id="merchant_growth", correction=correction,
        evidence_uris=["source/revision"], status="submitted", previous_knowledge_id="old",
        created_at=now, updated_at=now,
    ), source


def stage(service, *, trace="trace", target="new", **overrides):
    data, source = feedback(service, trace=trace)
    submitted = service.submit(data, actor=actor(), kind=FeedbackKind.OUTDATED, evidence_ids=[source.evidence_id])
    proposal = record(target, **{
        "supersedes": "old", "effective_from": SWITCH, "created_at": SWITCH, "updated_at": SWITCH,
        "content": "coupons are 20 credits", **overrides,
    })
    change = service.propose(
        submitted.feedback_id, actor=actor("reviewer"), expected_snapshot_id="initial",
        proposed_versions=(proposal,),
    )
    return submitted, change


def approve(service, change, *, approved=True):
    return service.review_change(change.change_id, actor=actor("reviewer"), approved=approved,
                                 at=datetime.now(UTC), note="Checked revision notice.")


def test_intake_permissions_idempotence_and_trace(setup):
    data, evidence = feedback(setup)
    first = setup.submit(data, actor=actor(), evidence_ids=[evidence.evidence_id])
    assert first == setup.submit(data, actor=actor(), evidence_ids=[evidence.evidence_id])
    assert setup.list_feedback(actor()) == (first,)
    assert not setup.list_feedback(actor(user="other"))
    detail = setup.feedback_detail(first.feedback_id, actor=actor())
    assert detail["knowledge_ids"] == ["old"] and detail["original_response"]["answer"] == "10 credits"
    assert detail["query"]["query_id"] == data.original_query_id
    for field, value in (("submitted_by", "other"), ("owner_id", "admin"), ("project_id", "user_growth"),
                         ("previous_knowledge_id", "unrelated")):
        with pytest.raises(AccessDenied):
            setup.submit(data.model_copy(update={field: value}), actor=actor())
    with pytest.raises(AccessDenied):
        setup.submit(data, actor=actor(), evidence_ids=["unobserved"])
    with pytest.raises(RecordNotFound):
        setup.submit(data, actor=actor().model_copy(update={"session_id": "other"}))
    assert setup.active_snapshot_id == "initial"
    assert not setup.list_pending_changes(actor())


def test_confirmation_links_occurrences_without_approving(setup):
    items = [feedback(setup, trace=key, status="needs_confirmation") for key in ("a", "b")]
    found = []
    for data, evidence in items:
        item = PendingConfirmation(
            request_id=f"confirm-{data.original_trace_id}", query_id=data.original_query_id,
            trace_id=data.original_trace_id, knowledge_snapshot_id="initial", as_of=AT,
            project_ids={"merchant_growth"}, conflicting_evidence_ids={evidence.evidence_id},
        )
        found.append(setup.capture_confirmation(
            actor=actor(), trace_id=data.original_trace_id, project_id="merchant_growth",
            kind=FeedbackKind.CONFLICT, issue="Conflict needs owner adjudication.", confirmation=item,
        ))
    assert found[0] == found[1] and found[0].status == "submitted"
    events = setup.audit_history(actor("reviewer"))
    assert events[-1]["action"] == "confirmation_linked" and events[-1]["trace_id"] == "b"


def test_approval_failure_and_apply_guards(setup):
    submitted, change = stage(setup)
    for user in (actor(), actor("reviewer", "user_growth")):
        with pytest.raises(AccessDenied):
            setup.review_change(change.change_id, actor=user, approved=True, at=datetime.now(UTC))
    with pytest.raises(WriteConflict):
        setup.release.prepare(actor=actor("reviewer"), change=change)
    rejected = approve(setup, change, approved=False)
    assert rejected.status == "rejected"
    with pytest.raises(WriteConflict):
        approve(setup, rejected)
    with pytest.raises(WriteConflict):
        setup.release.activate(actor=actor("publisher"), change=rejected)
    assert setup.list_feedback(actor())[0].feedback_id == submitted.feedback_id
    assert setup.list_feedback(actor())[0].review_note == "Checked revision notice."


def test_version_publish_history_and_rollback(setup):
    submitted, change = stage(setup)
    before_evidence = query(setup, actor())[0].evidence_id
    approved = approve(setup, change)
    with pytest.raises(AccessDenied):
        setup.release.activate(actor=actor(), change=approved)
    prepared = setup.release.prepare(actor=actor("reviewer"), change=approved)
    assert setup.active_snapshot_id == "initial"
    assert query(setup, actor())[0].evidence_id == before_evidence
    assert setup.artifacts.get("old", snapshot_id="initial").effective_to is None
    candidate_old = setup.artifacts.get("old", snapshot_id=prepared.snapshot_id)
    assert candidate_old.status == "superseded" and candidate_old.effective_to == SWITCH
    validated = setup.validate_change(change.change_id, actor=actor("reviewer"))
    report = setup.get_regression_result(actor("reviewer"), report_id=validated.regression_report_id)
    assert report["passed"] and report["deterministic"]["replacements"] == {"old": "new"}
    assert report["after"]["chunks"] > report["before"]["chunks"]
    with pytest.raises(AccessDenied):
        setup.get_regression_result(actor(), report_id=validated.regression_report_id)
    updated = next(row for row in setup.list_feedback(actor()) if row.feedback_id == submitted.feedback_id)
    applied = setup.apply(updated.feedback_id, actor=actor("publisher"), expected_updated_at=updated.updated_at)
    assert applied.applied_snapshot_id == prepared.snapshot_id
    with pytest.raises(WriteConflict):
        setup.release.activate(actor=actor("publisher"), change=validated)
    current = query(setup, actor())
    assert {e.knowledge_id for e in current} == {"new"} and current[0].evidence_id != before_evidence
    historical = query(setup, actor(), at=START, history=True)
    assert {e.knowledge_id for e in historical} == {"old"}
    assert {e.knowledge_id for e in query(setup, actor(project="user_growth"))} == {"unrelated"}
    with pytest.raises(AccessDenied):
        setup.release.rollback(actor=actor("publisher", "user_growth"), change_id=change.change_id,
                               expected_snapshot_id=prepared.snapshot_id)
    with pytest.raises(WriteConflict):
        setup.release.rollback(actor=actor("publisher"), change_id=change.change_id,
                               expected_snapshot_id=prepared.snapshot_id, target_snapshot_id="random")
    setup.rollback(applied.feedback_id, actor=actor("publisher"), expected_updated_at=applied.updated_at)
    assert setup.active_snapshot_id == "initial"
    assert query(setup, actor())[0].evidence_id == before_evidence
    assert [e["action"] for e in setup.audit_history(actor("reviewer"))] == [
        "submitted", "proposed", "approved", "prepared", "validated", "published", "rolled_back",
    ]


def test_regression_failure_and_index_failure_leave_active_unchanged(setup, monkeypatch):
    _, change = stage(setup)
    approve(setup, change)
    setup.agent_regression = lambda *_: {"passed": False, "provenance": "fake"}
    failed = setup.validate_change(change.change_id, actor=actor("reviewer"))
    assert failed.status == "failed" and failed.regression_report_id
    with pytest.raises(WriteConflict):
        setup.release.activate(actor=actor("publisher"), change=failed)
    _, second = stage(setup, trace="second", target="second")
    approve(setup, second)

    def fail(*_):
        raise BackendError("unavailable")

    monkeypatch.setattr(setup.artifacts, "build", fail)
    failed = setup.validate_change(second.change_id, actor=actor("reviewer"))
    assert failed.status == "failed"
    assert setup.get_regression_result(actor("reviewer"), report_id=failed.regression_report_id)["error"] == (
        "candidate_build_failed"
    )
    assert setup.active_snapshot_id == "initial"


@pytest.mark.parametrize("code,http_status", [(ModelErrorCode.TIMEOUT, None), (ModelErrorCode.API_STATUS, 429)])
def test_provider_failure_blocks_candidate_release(setup, code, http_status):
    def unavailable(*_):
        raise ModelError(code, status_code=http_status)

    _, change = stage(setup)
    approve(setup, change)
    setup.require_agent_regression = True
    setup.agent_regression = unavailable
    failed = setup.validate_change(change.change_id, actor=actor("reviewer"))
    report = setup.get_regression_result(actor("reviewer"), report_id=failed.regression_report_id)
    assert failed.status == "failed" and not report["passed"]
    with pytest.raises(WriteConflict):
        setup.release.activate(actor=actor("publisher"), change=failed)
    assert setup.active_snapshot_id == "initial"


def test_stale_base_concurrency_and_tampered_index(setup):
    validated = []
    for trace in ("first", "second"):
        _, change = stage(setup, trace=trace, target=trace)
        approve(setup, change)
        validated.append(setup.validate_change(change.change_id, actor=actor("reviewer")))
    first, second = validated
    manifest = setup.artifacts._directory(second.candidate.snapshot_id) / "qdrant/contextguard-index.json"
    manifest.write_text("{}", encoding="utf-8")
    with pytest.raises(BackendError):
        setup.release.activate(actor=actor("publisher"), change=second)
    assert setup.active_snapshot_id == "initial"
    setup.release.activate(actor=actor("publisher"), change=first)
    with pytest.raises(WriteConflict):
        setup.release.activate(actor=actor("publisher"), change=second)
    assert setup.active_snapshot_id == first.candidate.snapshot_id


def test_required_live_regression_fails_closed(setup):
    setup.require_agent_regression = True
    _, change = stage(setup)
    approve(setup, change)
    failed = setup.validate_change(change.change_id, actor=actor("reviewer"))
    report = setup.get_regression_result(actor("reviewer"), report_id=failed.regression_report_id)
    assert failed.status == "failed" and report["agent"]["reason"] == "required_agent_regression_unavailable"


def test_failed_feedback_requires_fresh_review(setup):
    feedback_row, change = stage(setup)
    approve(setup, change)
    setup.agent_regression = lambda *_: {"passed": False, "provenance": "fake"}
    failed = setup.validate_change(change.change_id, actor=actor("reviewer"))
    reopened = setup.reopen_failed(failed.change_id, actor=actor("reviewer"), reason="Correct the proposal.")
    assert reopened.feedback_id == feedback_row.feedback_id and reopened.status == "submitted"
    with pytest.raises(WriteConflict):
        setup.reopen_failed(failed.change_id, actor=actor("reviewer"), reason="Duplicate.")
    assert setup.list_pending_feedback(actor("reviewer"))[0]["feedback_id"] == reopened.feedback_id
    revised = setup.propose(
        reopened.feedback_id, actor=actor("reviewer"), expected_snapshot_id="initial",
        proposed_versions=(record("revised", supersedes="old", effective_from=SWITCH, updated_at=SWITCH),),
    )
    assert revised.change_id != failed.change_id and revised.status == "pending"
    assert setup.get_change(failed.change_id, actor=actor("reviewer")) == failed


def test_addition_and_revocation_preserve_original_snapshot(setup):
    data, _ = feedback(setup)
    submitted = setup.submit(data, actor=actor(), kind=FeedbackKind.OUTDATED)
    revoked = record(status="revoked", updated_at=SWITCH)
    future = record("future", document_id="separate", effective_from=AT + timedelta(days=1), updated_at=SWITCH)
    proposal = setup.propose(
        submitted.feedback_id, actor=actor("reviewer"), expected_snapshot_id="initial",
        proposed_versions=(revoked, future),
    )
    approve(setup, proposal)
    change = setup.validate_change(proposal.change_id, actor=actor("reviewer"))
    report = setup.get_regression_result(actor("reviewer"), report_id=change.regression_report_id)
    assert report["passed"] and report["deterministic"]["revoked"] == ["old"]
    assert report["deterministic"]["added"] == ["future"]
    setup.release.activate(actor=actor("publisher"), change=change)
    assert query(setup, actor()) == ()
    assert {e.knowledge_id for e in query(setup, actor(), at=future.effective_from)} == {"future"}
    assert setup.artifacts.get("old", snapshot_id="initial").status == "active"


def test_concurrent_publication_leaves_pinned_reader_on_original_snapshot(setup):
    changes = []
    for key in ("replacement-a", "replacement-b"):
        _, proposed = stage(setup, trace=key, target=key)
        approve(setup, proposed)
        changes.append(setup.validate_change(proposed.change_id, actor=actor("reviewer")))
    start = Barrier(2)

    def race(record):
        start.wait(timeout=5)
        try:
            return setup.release.activate(actor=actor("publisher"), change=record)
        except WriteConflict:
            return None

    with setup.open_active() as (pinned, resources), ThreadPoolExecutor(max_workers=2) as pool:
        assert pinned == "initial"
        outcomes = list(pool.map(race, changes))
        assert resources[pinned].dense.info(pinned).snapshot_id == pinned
        assert next(iter(resources[pinned].corpus.records)).strip()
    winners = [row for row in outcomes if row]
    assert len(winners) == 1 and setup.active_snapshot_id == winners[0].candidate.snapshot_id
    assert [row["action"] for row in setup.audit_history(actor("reviewer"))].count("published") == 1
