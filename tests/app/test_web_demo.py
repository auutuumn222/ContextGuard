from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from app.api import create_api
from app.governance import FakeGovernanceService
from app.reports import Reports
from app.service import WebService
from app.startup import LiveQuota, QuotaTraceRecorder
from contextguard.application import create_application
from contextguard.contracts import LLMRequest, ModelError, ModelErrorCode, TraceEvent
from contextguard.harness.demo import ExtractiveDemoModel


ROOT = Path(__file__).resolve().parents[2]
AS_OF = "2026-07-15T09:00:00+08:00"
SNAPSHOT = "synthetic-2026-07-after"
QUESTION = "商家增长项目的单店首单补贴金额是多少元？"


class SwitchableModel(ExtractiveDemoModel):
    fail = False

    def complete(self, request: LLMRequest):
        if self.fail:
            raise ModelError(ModelErrorCode.TIMEOUT)
        return super().complete(request)


@pytest.fixture(scope="module")
def web(tmp_path_factory):
    path = tmp_path_factory.mktemp("phase3b")
    fake = FakeGovernanceService()
    model = SwitchableModel()

    @contextmanager
    def open_test_service():
        with create_application(ROOT / "data", path, provider=model, offline=True, auxiliary_models=False) as app:
            service = WebService(app, Reports(ROOT), governance=fake, governance_reader=fake)
            service.mode, service.governance_mode, service.quota = "offline", "fake", None
            yield service, app

    with open_test_service() as (service, app):
        @contextmanager
        def bound():
            yield service

        with TestClient(create_api(bound), raise_server_exceptions=False) as client:
            yield client, service, model
    # The same local index path can reopen after resources and worker threads close.
    with create_application(ROOT / "data", path, provider=model, offline=True, auxiliary_models=False):
        pass


def identity(client, preset="manager"):
    result = client.post("/identities", json={"preset_id": preset})
    assert result.status_code == 200, result.text
    return {"Authorization": "Bearer " + result.json()["token"]}


def create_session(client, headers, project=None):
    result = client.post("/sessions", headers=headers, json={"project_id": project, "snapshot_id": SNAPSHOT})
    assert result.status_code == 201, result.text
    return "/sessions/" + result.json()["id"]


def chat(client, path, headers, query=QUESTION, *, as_of=AS_OF):
    result = client.post(path + "/chat", headers=headers, json={"query": query, "as_of": as_of})
    assert result.status_code == 200, result.text
    return result.json()


def test_health_and_trusted_simulated_identity(web):
    client, _, _ = web
    assert client.get("/health").json()["mode"] == "offline"
    assert client.get("/projects").status_code == 401
    assert client.get("/health", headers={"Host": "untrusted.invalid"}).status_code == 403
    assert client.post("/identities", json={"preset_id": "manager", "role": "admin"}).status_code == 422
    assert client.post("/identities", json={"preset_id": "admin"}).status_code == 403
    operator = identity(client, "merchant")
    assert client.get("/projects", headers=operator).json() == ["merchant_growth"]
    assert client.post("/sessions", headers=operator, json={
        "project_id": "creator_marketing", "snapshot_id": SNAPSHOT,
    }).status_code == 403


def test_multi_turn_clarification_trace_evidence_and_reset(web):
    client, _, _ = web
    actor = identity(client)
    path = create_session(client, actor)
    first = chat(client, path, actor, "补贴是多少？")
    assert first["response"]["status"] == "needs_clarification"
    result = client.post(path + "/clarification", headers=actor, json={"reply": "商家增长项目的单店首单补贴"})
    assert result.status_code == 200, result.text
    turn = result.json()
    assert turn["response"]["status"] == "answered", turn
    assert datetime.fromisoformat(turn["response"]["metadata"]["as_of"]) == datetime.fromisoformat(AS_OF)
    answer_path = f"{path}/answers/{turn['response']['trace_id']}"
    events = client.get(answer_path + "/trace", headers=actor).json()
    assert any(e["step_id"].endswith(":context_budget") for e in events)
    assert any(e["step_id"].endswith(":verified") for e in events)
    assert "reasoning_content" not in str(events)
    cite = turn["response"]["citations"][0]
    evidence_path = answer_path + "/evidence/" + cite["evidence_id"]
    evidence = client.get(evidence_path, headers=actor).json()
    assert evidence["verified"] and evidence["content"] and evidence["title"]
    assert evidence["project_id"] == "merchant_growth"
    other = identity(client)
    assert client.get(evidence_path, headers=other).status_code == 404
    assert client.get(answer_path + "/trace", headers=other).status_code == 404
    assert client.get(answer_path + "/evidence/nonexistent", headers=actor).status_code == 404
    followup = chat(client, path, actor, "那同一项补贴可申报的履约窗口是多少天？")
    assert followup["response"]["status"] == "answered", followup
    switched = chat(client, path, actor, "切换到用户增长项目，首购券面额是多少？")
    assert switched["response"]["metadata"]["resolved_project_ids"] == ["user_growth"]
    assert client.delete(path, headers=actor).status_code == 204
    assert client.get(answer_path, headers=actor).status_code == 404


def test_knowledge_snapshot_and_history_acl(web):
    client, _, _ = web
    actor = identity(client, "merchant")
    snapshots = client.get("/snapshots", headers=actor, params={"as_of": AS_OF}).json()
    assert len(snapshots) == 2 and all(row["projects"] == 1 and row["chunks"] > 0 for row in snapshots)
    assert all(row["dense"] and row["sparse"] for row in snapshots)
    knowledge = f"/knowledge/{SNAPSHOT}"
    rows = client.get(knowledge, headers=actor, params={"project_id": "merchant_growth"}).json()
    assert rows and {row["project_id"] for row in rows} <= {None, "merchant_growth"}
    assert all("content" not in row and "allowed_roles" not in row for row in rows)
    assert client.get(knowledge, headers=actor, params={"project_id": "creator_marketing"}).status_code == 403
    matches = client.get(knowledge, headers=actor, params={"keyword": "150元"}).json()
    assert "m_subsidy-v2" in {row["knowledge_id"] for row in matches}
    restricted = create_session(client, actor)
    denied = chat(client, restricted, actor, "达人营销项目的合作准入规则是什么？")
    assert denied["response"]["status"] == "access_denied"
    assert denied["metrics"]["model_calls"] == 0 and denied["evidence"] == []
    assert client.get(knowledge + "/c_entry-v1/history", headers=actor).status_code == 404
    history = client.get(knowledge + "/m_subsidy-v2/history", headers=actor).json()
    assert [row["version"] for row in history] == ["v1", "v2"]
    assert history[-1]["supersedes"] == history[0]["knowledge_id"]
    assert history[0]["effective_to"] == history[-1]["effective_from"]


def test_feedback_submit_review_unavailable_and_owner(web):
    client, service, _ = web
    actor = identity(client, "merchant")
    path = create_session(client, actor)
    turn = chat(client, path, actor)
    assert turn["response"]["status"] == "answered", turn
    payload = {"trace_id": turn["response"]["trace_id"], "category": "提交纠错",
               "correction": "请复核补贴办理条款。", "evidence_ids": [turn["evidence"][0]["id"]]}
    created = client.post(path + "/feedback", headers=actor, json=payload)
    assert created.status_code == 201, created.text
    record = created.json()
    assert client.get("/feedback/mine", headers=actor).json()[0]["feedback_id"] == record["feedback_id"]
    assert client.get("/feedback/mine", headers=identity(client, "merchant")).json() == []
    assert client.get("/approvals", headers=actor).status_code == 403
    reviewer = identity(client, "maintainer")
    queue = client.get("/approvals", headers=reviewer).json()
    assert queue["feedback"][0]["question"] == QUESTION
    assert queue["feedback"][0]["original_rules"][0]["content"]
    approval = "/approvals/" + record["feedback_id"]
    review = {"approved": False, "expected_updated_at": record["updated_at"], "note": "需补充正式依据"}
    assert client.post(approval, headers=actor, json=review).status_code == 403
    assert client.post(approval, headers=reviewer, json=review).json()["status"] == "rejected"
    assert client.post(approval, headers=reviewer, json=review).status_code == 409
    assert client.get("/feedback/mine", headers=actor).json()[0]["review_note"] == review["note"]
    governance = service.governance
    try:
        service.governance = None
        assert client.post(path + "/feedback", headers=actor, json=payload).status_code == 503
        assert client.get("/approvals", headers=reviewer).status_code == 503
    finally:
        service.governance = governance


def test_reports_and_safe_model_error(web):
    client, _, model = web
    actor = identity(client)
    catalog = client.get("/evaluation", headers=actor).json()
    assert catalog["dataset"]["splits"]["test"] > 0
    assert "fake" in catalog["report_kinds"]
    assert client.get("/evaluation/framework-smoke", headers=actor).json()["kind"] == "fake"
    if "phase24-pilot" in catalog["reports"]:
        pilot = client.get("/evaluation/phase24-pilot", headers=actor).json()
        assert pilot["kind"] == "pilot" and len(pilot["methods"]) == 4
        assert any(row["status"] == "insufficient_evidence" for row in pilot["failures"])
    assert client.get("/evaluation/private-report", headers=actor).status_code == 404
    path = create_session(client, actor)
    assert client.post(path + "/chat", headers=actor, json={"query": QUESTION, "as_of": "2026-07-15"}).status_code == 422
    model.fail = True
    try:
        result = chat(client, path, actor)
        assert result["response"]["status"] == "error"
        assert result["response"]["metadata"]["reason"] == "model_failure"
        assert result["response"]["answer"] is None
        assert result["evidence"] == []
    finally:
        model.fail = False


def test_request_gate_carries_over_and_stops_on_rate_limit(tmp_path):
    path = tmp_path / "budget.sqlite"
    quota = LiveQuota(path, 2)
    quota.charge()
    assert LiveQuota(path, 2).info()["used"] == 1
    events = []
    recorder = QuotaTraceRecorder(type("Recorder", (), {"record": staticmethod(events.append)})(), quota)
    event = TraceEvent(trace_id="trace", step_id="1:model", event_type="error", timestamp=datetime.now(UTC),
                       metadata={"http_status": 429})
    recorder.record(event)
    assert events == [event]
    restarted = LiveQuota(path, 30)
    assert restarted.info()["stopped_http"] == 429
    with pytest.raises(ModelError):
        restarted.charge()
