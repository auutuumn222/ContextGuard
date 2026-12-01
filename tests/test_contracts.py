from datetime import UTC, datetime
from typing import get_type_hints

import pytest
from pydantic import ValidationError

from contextguard import contracts as c

TIME = "2026-07-18T08:00:00+08:00"


def identity(**updates):
    fields = dict(user_id="u1", role="member", allowed_projects=["p1"], session_id="s1")
    return c.UserContext(**(fields | updates))


def knowledge(**updates):
    fields = dict(
        knowledge_id="k1", document_id="d1", project_id="p1", scope="project",
        topic="发布", title="发布规则", content="  双人审批\n", version="v1",
        status="active", effective_from=TIME, source_type="policy",
        source_uri="https://example.org/rules/v1", authority_level=2,
        allowed_roles=["member"], created_at=TIME, updated_at=TIME,
    )
    return c.KnowledgeRecord(**(fields | updates))


def evidence(**updates):
    fields = dict(
        evidence_id="ev1", knowledge_id="k1", chunk_id="c1", project_id="p1",
        content="双人审批", version="v1", status="active", eligibility="current_rule",
        source_uri="https://example.org/rules/v1", retrieval_score=0.4,
    )
    return c.Evidence(**(fields | updates))


def test_contract_json_round_trips():
    user = identity(current_project="p1")
    request = c.QueryRequest(query_id="q1", query="需要几人审批？", user_context=user, as_of=TIME)
    retrieval = c.RetrievalRequest(
        query=request.query, user_context=user, project_ids=["p1"], as_of=TIME, top_k=10,
    )
    item = evidence()
    retrieved = c.RetrievalResult(
        request_id="r1", evidence=[item],
        retrieval_metadata=c.RetrievalMetadata(knowledge_snapshot_id="snap1", strategy="rrf"),
    )
    state = c.AgentState(request=request, resolved_projects=["p1"], evidence=[item], max_steps=3)
    response = c.AgentResponse(
        answer="双人审批", status="answered", trace_id="tr1", model_origins=["live"],
        citations=[c.Citation(evidence_id=item.evidence_id, source_uri=item.source_uri)],
    )
    feedback = c.FeedbackRecord(
        feedback_id="f1", submitted_by="u1", original_query_id="q1", original_trace_id="tr1",
        status="submitted", correction="请确认新版规则", created_at=TIME, updated_at=TIME,
    )
    case = c.BenchmarkCase(
        case_id="b1", category="project", question=request.query, user_context=user,
        as_of=TIME, knowledge_snapshot_id="snap1", expected_status="answered",
        expected_evidence_ids=["ev1"], expected_project_ids=["p1"],
    )
    scored = c.EvaluationResult(
        case_id="b1", answer_correct=True, citation_correct=True, behavior_correct=True,
        permission_violation=False, latency_ms=12.5,
    )
    record = knowledge()
    for model in (record, user, request, retrieval, item, retrieved, state, response, feedback, case, scored):
        assert type(model).model_validate_json(model.model_dump_json()) == model
    assert record.effective_from == datetime(2026, 7, 18, tzinfo=UTC)
    assert record.content == "  双人审批\n"


@pytest.mark.parametrize("bad", ["2026-07-18T08:00:00", "1784332800", 1784332800, datetime(2026, 7, 18)])
def test_reject_implicit_timezone(bad):
    with pytest.raises(ValidationError, match="timezone|offset"):
        knowledge(effective_from=bad)


@pytest.mark.parametrize("updates", [
    {"scope": "global"}, {"project_id": None}, {"effective_to": TIME},
    {"supersedes": "k1"}, {"status": "superseded"},
])
def test_invalid_knowledge_version(updates):
    with pytest.raises(ValidationError):
        knowledge(**updates)


def test_authorization_boundary_and_agent_budget():
    assert get_type_hints(c.Retriever.retrieve)["request"] is c.AuthorizedRetrievalRequest
    assert get_type_hints(c.PermissionPolicy.authorize)["return"] is c.AuthorizedRetrievalRequest
    with pytest.raises(ValidationError, match="allowed_projects"):
        identity(current_project="p2")
    request = c.QueryRequest(query_id="q1", query="规则", user_context=identity(), as_of=TIME)
    with pytest.raises(ValidationError, match="resolved_projects"):
        c.AgentState(request=request, resolved_projects=["p2"], max_steps=1)
    with pytest.raises(ValidationError, match="step_count"):
        c.AgentState(request=request, step_count=2, max_steps=1)
    with pytest.raises(ValidationError, match="extra"):
        c.ExcludedSummary.model_validate({"denied_ids": ["restricted-evidence"]})


@pytest.mark.parametrize("status,eligibility", [
    ("pending", "current_rule"), ("superseded", "current_rule"),
    ("revoked", "historical_rule"), ("active", "pending_background"),
])
def test_evidence_status_separates_pending_and_history(status, eligibility):
    with pytest.raises(ValidationError, match="eligibility"):
        evidence(status=status, eligibility=eligibility)
    assert evidence(status="pending", eligibility="pending_background")
    assert evidence(status="superseded", eligibility="historical_rule")


def test_agent_response_status_payloads():
    with pytest.raises(ValidationError, match="answer and citations"):
        c.AgentResponse(status="answered", trace_id="tr1", model_origins=[])
    with pytest.raises(ValidationError, match="clarification_question"):
        c.AgentResponse(status="needs_clarification", trace_id="tr1", model_origins=[])
    with pytest.raises(ValidationError, match="confirmation_request_id"):
        c.AgentResponse(status="needs_confirmation", trace_id="tr1", model_origins=[])
    with pytest.raises(ValidationError, match="cannot expose"):
        c.AgentResponse(status="access_denied", answer="规则", trace_id="tr1", model_origins=[])


@pytest.mark.parametrize("agent_origins,run_origins", [(["fake"], []), ([], ["fake"]), (["live"], ["live", "fake"])])
def test_formal_evaluation_rejects_fake(agent_origins, run_origins):
    case = c.BenchmarkCase(
        case_id="b1", category="project", question="规则", user_context=identity(), as_of=TIME,
        knowledge_snapshot_id="snap1", expected_status="insufficient_evidence",
    )
    response = c.AgentResponse(
        status="insufficient_evidence", trace_id="tr1", model_origins=agent_origins,
    )
    with pytest.raises(ValidationError, match="rejects Fake"):
        c.FormalEvaluationInput(case=case, response=response, latency_ms=10, model_origins=run_origins)
