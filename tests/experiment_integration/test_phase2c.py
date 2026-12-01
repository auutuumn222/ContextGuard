"""Offline wiring and scoring checks. HTTP replies here are synthetic test fixtures."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import sys

import httpx
import pytest

from contextguard.contracts import ChatMessage, LLMRequest, LLMResponse
from contextguard.evaluation import FakeProvenanceError
from contextguard.evaluation.integration.knowledge import BenchmarkKnowledge
from contextguard.evaluation.integration.phase2c_cases import select_cases
from contextguard.evaluation.integration.phase2c_journal import Budget, Journal, Pause, exclusive_run
from contextguard.evaluation.integration.phase2c_report import checkpoint, evaluate, group_attempts, prediction
from contextguard.evaluation.integration.phase2c_runner import ExperimentMethod, ExperimentRunner
from contextguard.harness.demo import ExtractiveDemoModel
import contextguard.evaluation.integration.phase2c_runner as integration
from contextguard.models import LLMSettings, OpenAICompatibleLLMProvider
from contextguard.observability import JSONLTraceRecorder
from contextguard.retrieval import BGEEmbeddingProvider
from contextguard.retrieval.baselines import BaselineConfig, BaselineStrategy
from contextguard.retrieval.embedding import EmbeddingSettings
from scripts.experiments import run_baselines

DATA = Path(__file__).resolve().parents[2] / "data"
SETTINGS = LLMSettings(model="test-model", api_key="test-only", base_url="http://localhost/v1")


@pytest.fixture
def development():
    dataset, cases = select_cases(DATA, "dev", None)
    return dataset, {item.case.case_id: item for item in cases}


def request():
    return LLMRequest(messages=(ChatMessage(role="user", content="hello"),), max_completion_tokens=10)


def test_experiment_selection_does_not_load_reserved_splits(tmp_path, monkeypatch):
    from contextguard.evaluation import Dataset

    original = Dataset.load

    def load_only_dev(dataset, split):
        assert split == "dev"
        return original(dataset, split)

    monkeypatch.setattr(Dataset, "load", load_only_dev)
    dataset, items = select_cases(DATA, "dev", None)
    assert len(items) == 40
    BenchmarkKnowledge(dataset, tmp_path, cases=(item.case for item in items)).publish()


def test_budget_reserves_concurrently_and_retains_uncertain_charge(tmp_path):
    path = tmp_path / "checkpoint.sqlite"
    budget = Budget(1, 25, Decimal("0.00005"), Decimal("1"), Decimal("2"), 10)
    with closing(sqlite3.connect(path, check_same_thread=False)) as db:
        journal = Journal(db, budget)
        ids = [journal.start("direct_llm", str(index)) for index in range(2)]

        def admit(attempt_id):
            try:
                return journal.reserve(attempt_id, request())
            except Pause as exc:
                return str(exc)

        with ThreadPoolExecutor(2) as pool:
            assert set(pool.map(admit, ids)) == {None, "request_budget_exhausted"}
    with closing(sqlite3.connect(path)) as db:
        journal = Journal(db, budget)
        assert journal.spend()["requests_without_usage"] == 1
        assert journal.spend()["tokens_accounted_for_budget"] == 25
        assert Decimal(journal.spend()["cost_accounted_for_budget"]) == Decimal("0.000035")


def test_budget_uses_per_request_reservations_and_rejects_model_drift(tmp_path):
    with closing(sqlite3.connect(tmp_path / "db.sqlite")) as db:
        journal = Journal(db, Budget(None, 26, None, None, None, 10))
        first = journal.start("direct_llm", "a")
        journal.reserve(first, request())
        second = journal.start("direct_llm", "b")
        with pytest.raises(Pause, match="token_budget"):
            journal.reserve(second, request())
        reply = LLMResponse(content="receipt", model="revision-1", origin="live",
                            usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0})
        journal.finish_request(first, "response", response=reply)
        recovered = journal.start("direct_llm", "a")
        assert journal.reserve(recovered, request()) == reply
        journal.reserve(second, request())
        assert journal.finish_request(second, "response", response=reply.model_copy(
            update={"model": "revision-2"})) == "model_version_mismatch"
        with pytest.raises(Pause, match="model_version_mismatch"):
            journal.reserve(recovered, request())


def test_agent_reserves_every_model_call_under_the_shared_journal(tmp_path):
    with closing(sqlite3.connect(tmp_path / "db.sqlite")) as db:
        journal = Journal(db, Budget(2, None, None, None, None, 16))
        attempt = journal.start("contextguard_agent", "one")
        for index in (0, 1):
            journal.reserve(attempt, request(), request_index=index, replay=False)
            journal.finish_request(attempt, "transport", request_index=index)
        with pytest.raises(Pause, match="request_budget_exhausted"):
            journal.reserve(attempt, request(), request_index=2, replay=False)
        assert [row["request_index"] for row in journal.requests()] == [0, 1]


def test_output_single_writer(tmp_path):
    with exclusive_run(tmp_path):
        with pytest.raises(ValueError, match="in use"):
            with exclusive_run(tmp_path):
                pytest.fail("second writer obtained a lease")
    with exclusive_run(tmp_path):
        pass


def install_http_mock(monkeypatch, handler):
    def factory(settings):
        return OpenAICompatibleLLMProvider(settings, transport=httpx.MockTransport(handler))
    monkeypatch.setattr(integration, "OpenAICompatibleLLMProvider", factory)


def reply(text):
    return httpx.Response(200, json={
        "model": "test-revision", "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 22, "completion_tokens": 4, "total_tokens": 26},
    })


def test_pilot_gate_retry_promotion_and_resume(tmp_path, monkeypatch):
    seen = []

    def handler(http_request):
        body = json.loads(http_request.content)
        assert body["model"] == "test-model"
        assert body["temperature"] == 0 and body["max_completion_tokens"] == 512
        seen.append(body["messages"][1]["content"])
        return httpx.Response(503) if len(seen) == 1 else reply("无法确定。")

    install_http_mock(monkeypatch, handler)
    monkeypatch.setattr(run_baselines, "sleep", lambda _: None)
    monkeypatch.setattr(run_baselines, "OUTPUT_ROOT", tmp_path)
    monkeypatch.setenv("CONTEXTGUARD_LLM_MODEL", "test-model")
    monkeypatch.setenv("CONTEXTGUARD_LLM_API_KEY", "local-test-secret")
    monkeypatch.setenv("CONTEXTGUARD_LLM_BASE_URL", "http://localhost/v1")
    output = tmp_path / "cli-run"

    def cli(*flags):
        monkeypatch.setattr(sys, "argv", [
            "run_baselines.py", "--run-id", "test-run", "--output", str(output),
            "--method", "direct_llm", "--concurrency", "2", *flags,
        ])
        return run_baselines.run(run_baselines.arguments())

    assert cli("--max-requests", "1") == 1
    assert len(seen) == 1
    assert cli("--stage", "full", "--resume", "--limit", "3") == 1
    assert len(seen) == 1
    assert cli("--resume") == 0
    assert len(seen) == 8
    first_outcome = json.loads((output / "summary.json").read_text(encoding="utf-8"))
    assert first_outcome["operational_failure_counts"]["model_failure"] == 1
    assert first_outcome["methods"]["direct_llm"]["pilot_dev"]["metrics"][
        "unauthorized_retrieval_rate"] == {"n": 0, "value": None}
    assert cli("--stage", "full", "--resume", "--limit", "3") == 0
    assert len(seen) == 9
    assert cli("--stage", "full", "--resume", "--limit", "3") == 0
    assert len(seen) == 9
    with pytest.raises(ValueError, match="configuration mismatch"):
        cli("--resume", "--model", "different-model")
    assert len(seen) == 9
    for name in ("run_config.json", "predictions.jsonl", "per_case_metrics.jsonl", "failure_cases.jsonl",
                 "summary.csv", "summary.json", "execution_manifest.json"):
        assert "local-test-secret" not in (output / name).read_text(encoding="utf-8")


def test_formal_fake_origin_is_rejected(development, tmp_path, monkeypatch):
    class FakeProvider:
        origin = "fake"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

    monkeypatch.setattr(integration, "OpenAICompatibleLLMProvider", lambda _: FakeProvider())
    _, cases = development
    with closing(sqlite3.connect(tmp_path / "db.sqlite")) as db:
        journal = Journal(db, Budget(None, None, None, None, None, 256))
        runner = ExperimentRunner(SETTINGS, BaselineConfig(), JSONLTraceRecorder(tmp_path / "trace.jsonl"), journal)
        with pytest.raises(FakeProvenanceError):
            runner.attempt(BaselineStrategy.DIRECT, cases["CG-001"], 30)
        assert all(entry["result"] is None for entry in journal.attempts())


def test_rag_uses_real_local_index_with_mock_http(development, tmp_path, monkeypatch):
    pytest.importorskip("qdrant_client")
    pytest.importorskip("jieba")
    dataset, items = development
    case = items["CG-002"]
    sid = case.case.knowledge_snapshot_id
    embedding = BGEEmbeddingProvider(EmbeddingSettings(local_files_only=True))
    from contextguard.retrieval.embedding import EmbeddingLoadError

    try:
        embedding.embed(("offline index smoke",))
    except EmbeddingLoadError:
        pytest.skip("pinned BGE model is unavailable locally")
    bodies = []

    def handler(http_request):
        body = json.loads(http_request.content)
        try:
            user = json.loads(body["messages"][-1]["content"])
        except ValueError:
            return reply("没有授权证据支持结论。")
        if "tools" in user:
            if "resolve_project" in [item["name"] for item in user["tools"]]:
                return reply(json.dumps({"action": "resolve_project", "arguments": {"intent": "history"}}))
        if "references" not in user:
            result = ExtractiveDemoModel().complete(LLMRequest(messages=body["messages"]))
            return reply(result.content)
        assert user["question"] == case.case.question
        assert user["references"]
        is_vanilla = "eligibility" not in user["references"][0]
        first_vanilla = is_vanilla and not any("eligibility" not in b["references"][0] for b in bodies)
        bodies.append(user)
        return reply("当时为6单。[E999]" if first_vanilla else "当时为6单。[E1]")

    install_http_mock(monkeypatch, handler)
    methods = [BaselineStrategy.VANILLA, BaselineStrategy.METADATA]
    knowledge = BenchmarkKnowledge(dataset, tmp_path / "knowledge", cases=[case.case])
    with ExitStack() as stack:
        db = stack.enter_context(closing(sqlite3.connect(tmp_path / "db.sqlite", check_same_thread=False)))
        journal = Journal(db, Budget(None, None, None, None, None, 256))
        trace = JSONLTraceRecorder(tmp_path / "trace.jsonl")
        runner = ExperimentRunner(SETTINGS, BaselineConfig(), trace, journal)
        runner.prepare(stack, [*methods, ExperimentMethod.AGENT], knowledge, embedding, [sid])
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(runner.attempt, method, case, 60) for method in methods]
            runs = [future.result() for future in futures]
        assert runs[0]["error"] == "parse_failure"
        assert runs[0]["unknown_citation_labels"] == ["E999"] and runs[0]["retryable"]
        runs[0] = runner.attempt(BaselineStrategy.VANILLA, case, 60)
        assert journal.spend()["requests_reserved"] == 3
        for method, run in zip(methods, runs, strict=True):
            assert run["error"] is None
            observed = run["observation"]
            assert observed["response"]["citations"][0]["evidence_id"] == run["retrieval"]["evidence"][0]["evidence_id"]
            assert observed["token_usage"]["total_tokens"] == 26
            assert evaluate(prediction(method, case, run), case, dataset.snapshots.load(sid))[
                "metrics"]["unauthorized_retrieval_rate"] is False
        assert any(ref.get("eligibility") == "historical_rule" for body in bodies for ref in body["references"])
        assert any(set(body["references"][0]) == {"id", "text"} for body in bodies)
        assert len(list(trace.read())) == 6
        assert completed_prediction(journal, BaselineStrategy.METADATA, case.case.case_id)
        direct = runner.attempt(ExperimentMethod.DIRECT, case, 60)
        agent = runner.attempt(ExperimentMethod.AGENT, case, 60)
        assert direct["error"] is None and agent["error"] is None
        assert agent["model_calls"] == agent["measured_requests"] >= 3
        assert agent["observation"]["retrieval_steps"]
        assert agent["observation"]["token_usage"]["total_tokens"] == 26 * agent["model_calls"]
        scored = evaluate(prediction(ExperimentMethod.AGENT, case, agent), case, dataset.snapshots.load(sid))
        assert scored["evaluator_version"] == "evaluator_v2"
        assert scored["metrics"]["unauthorized_retrieval_rate"] is False


def completed_prediction(journal, method, case_id):
    observation = checkpoint(group_attempts(journal.attempts())[(method, case_id)])["observation"]
    return observation["response"]["answer"]
