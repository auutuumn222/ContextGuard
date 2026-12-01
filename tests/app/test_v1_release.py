from contextlib import contextmanager
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from app.api import create_api
from app.release_demo import ReleaseDemoPlan
from app.reports import Reports
from app.service import WebService
from app.serving import ServingApplication
from contextguard.contracts import ModelOrigin
from contextguard.feedback.artifacts import SnapshotArtifacts
from contextguard.feedback.service import GovernancePermissions, SQLiteGovernance
from contextguard.harness.demo import ExtractiveDemoModel
from contextguard.knowledge import KnowledgeAccessRules
from contextguard.observability import JSONLTraceRecorder

ROOT = Path(__file__).resolve().parents[2]
BASE = "synthetic-2026-07-before"
QUESTION = "商家增长项目中，新商家完成首单后，单店首单补贴是多少元？"


class LocalEmbedding:
    model_name, dimension, fingerprint, origin = "fixture", 2, "v1-test", ModelOrigin.FAKE

    def embed_query(self, text):
        return (1.0, 0.1) if "首单补贴" in text else (0.1, 1.0)

    def embed(self, texts):
        return [self.embed_query(text) for text in texts]


@pytest.fixture
def workspace(tmp_path):
    plan = ReleaseDemoPlan(ROOT / "data")
    rules = KnowledgeAccessRules(
        projects={"merchant_growth", "creator_marketing", "user_growth"},
        roles={"operator", "project_manager", "knowledge_maintainer"},
        project_publishers={"knowledge_maintainer"}, global_publishers=set(),
    )

    @contextmanager
    def start():
        artifacts = SnapshotArtifacts(tmp_path, rules, LocalEmbedding())
        governance = SQLiteGovernance(tmp_path, artifacts, GovernancePermissions(
            frozenset({"knowledge_maintainer"}), frozenset({"knowledge_maintainer"}),
        ), require_agent_regression=False)
        governance.initialize(BASE, tuple(plan.before.values()))
        trace = JSONLTraceRecorder(tmp_path / "agent.jsonl")
        app = ServingApplication(governance, ExtractiveDemoModel(), trace, trace, offline=True)
        web = WebService(app, Reports(ROOT), governance=governance, release_plan=plan, serialize_turns=True)
        web.mode, web.governance_mode, web.quota = "offline", "real", None

        @contextmanager
        def lifespan():
            yield web

        with TestClient(create_api(lifespan)) as client:
            yield client, web

    return start


def make_actor(client, preset):
    response = client.post("/identities", json={"preset_id": preset})
    return {"Authorization": "Bearer " + response.json()["token"]}


def session(client, actor, snapshot, project):
    response = client.post("/sessions", headers=actor, json={"snapshot_id": snapshot, "project_id": project})
    assert response.status_code == 201, response.text
    return "/sessions/" + response.json()["id"]


def ask(client, actor, path, question=QUESTION):
    response = client.post(path + "/chat", headers=actor, json={
        "query": question, "as_of": "2026-07-20T09:00:00+08:00",
    })
    assert response.status_code == 200, response.text
    return response.json()


def test_governance_changes_serving_snapshot_without_replacing_web_session(workspace):
    with workspace() as (client, web):
        operator, reviewer = make_actor(client, "merchant"), make_actor(client, "maintainer")
        path = session(client, operator, BASE, "merchant_growth")
        original = ask(client, operator, path)["response"]
        assert original["status"] == "answered" and "120元" in original["answer"]
        body = {"trace_id": original["trace_id"], "category": "知识过期", "correction": "核对正式通知",
                "evidence_ids": [e["evidence_id"] for e in original["citations"]],
                "material_id": "m_subsidy-v2"}
        saved = client.post(path + "/feedback", headers=operator, json=body)
        assert saved.status_code == 201, saved.text
        feedback_id = saved.json()["feedback_id"]
        assert client.post(path + "/feedback", headers=operator, json=body).json()["feedback_id"] == feedback_id
        assert client.get(f"/feedback/details/{feedback_id}", headers=make_actor(client, "growth")).status_code == 403
        assert client.get("/health").json()["active_snapshot_id"] == BASE
        proposal = client.post(f"/feedback/{feedback_id}/proposal", headers=reviewer, json={
            "expected_snapshot_id": BASE, "material_id": "m_subsidy-v2",
        })
        assert proposal.status_code == 201, proposal.text
        url = "/changes/" + proposal.json()["change_id"]
        assert client.post(url + "/review_approve", headers=operator, json={}).status_code == 403
        assert client.post(url + "/review_approve", headers=reviewer, json={}).status_code == 200
        prepared = client.post(url + "/prepare", headers=reviewer, json={}).json()
        candidate = prepared["candidate"]["snapshot_id"]
        assert client.get(f"/knowledge/{candidate}", headers=reviewer).status_code == 404
        assert client.post(url + "/publish", headers=reviewer,
                           json={"reason": "checked", "expected_snapshot_id": BASE}).status_code == 409
        guard = web.governance
        guard.require_agent_regression = True
        failed = client.post(url + "/validate", headers=reviewer, json={}).json()
        assert failed["status"] == "failed" and guard.active_snapshot_id == BASE
        # Independently exercise the successful route using a controlled gate verdict.
        assert client.post(url + "/reopen", headers=reviewer, json={"reason": "fixture retest"}).status_code == 200
        again = client.post(f"/feedback/{feedback_id}/proposal", headers=reviewer, json={
            "expected_snapshot_id": BASE, "material_id": "m_subsidy-v2",
        }).json()
        url = "/changes/" + again["change_id"]
        assert client.post(url + "/review_approve", headers=reviewer, json={}).status_code == 200
        guard.agent_regression = lambda *_: {"provenance": "live", "passed": True}
        validated = client.post(url + "/validate", headers=reviewer, json={}).json()
        assert validated["status"] == "validated", validated
        candidate = validated["candidate"]["snapshot_id"]
        publish = {"reason": "checked", "expected_snapshot_id": BASE}
        assert client.post(url + "/publish", headers=operator, json=publish).status_code == 403
        assert client.post(url + "/publish", headers=reviewer, json=publish).status_code == 200
        assert client.post(url + "/publish", headers=reviewer, json=publish).status_code == 409
        current = ask(client, operator, path)
        assert current["metrics"]["snapshot_id"] == candidate
        assert "150元" in current["response"]["answer"]
        source = original["citations"][0]["evidence_id"]
        evidence_url = path + f"/answers/{original['trace_id']}/evidence/{source}"
        assert client.get(evidence_url, headers=operator).json()["knowledge_id"] == "m_subsidy-v1"
        assert client.get(evidence_url, headers=reviewer).status_code == 404
    with workspace() as (client, _):
        assert client.get("/health").json()["active_snapshot_id"] == candidate
        reviewer = make_actor(client, "maintainer")
        assert client.post(url + "/rollback", headers=reviewer,
                           json={"reason": "rollback", "expected_snapshot_id": candidate}).status_code == 200
    with workspace() as (client, _):
        assert client.get("/health").json()["active_snapshot_id"] == BASE


def test_runtime_confirmation_is_persisted_and_deduplicated(workspace):
    with workspace() as (client, _):
        user = make_actor(client, "creator")
        path = session(client, user, BASE, "creator_marketing")
        question = "达人营销项目常规合作账号的近月有效内容门槛是什么？"
        first = ask(client, user, path, question)["response"]
        second = ask(client, user, path, question)["response"]
        assert first["status"] == second["status"] == "needs_confirmation"
        assert first["metadata"]["confirmation_feedback_id"] == second["metadata"]["confirmation_feedback_id"]
    with workspace() as (client, _):
        records = client.get("/approvals", headers=make_actor(client, "maintainer")).json()["confirmations"]
        assert len(records) == 1 and records[0]["id"] == first["confirmation_request_id"]
