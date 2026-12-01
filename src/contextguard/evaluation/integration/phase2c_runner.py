"""Run the existing baselines with experiment-owned resources and model accounting."""

from contextlib import ExitStack
from dataclasses import asdict
import re
from enum import StrEnum
from time import perf_counter
from uuid import uuid4

from contextguard.application import AgentApplication, SnapshotResources
from contextguard.contracts import (
    BackendError, LLMRequest, LLMResponse, ModelError, ModelErrorCode, ModelOrigin,
)
from contextguard.evaluation.runner import check_origins
from contextguard.harness.runtime import RuntimeConfig
from contextguard.observability import JSONLTraceRecorder
from contextguard.models import LLMSettings, OpenAICompatibleLLMProvider
from contextguard.retrieval import BM25Index, DenseIndex, MetadataAwareRetriever
from contextguard.retrieval.baselines import BaselineConfig, BaselineRunner, BaselineStatus, BaselineStrategy

from .agent import AgentEvaluationRunner
from .baselines import project_baseline_run
from .phase2c_cases import ExperimentCase
from .phase2c_journal import Journal, Pause

RETRY_HTTP = {408, 429, 500, 502, 503, 504}
CITATION_LABEL = re.compile(r"\[(E[0-9]+)\]")


class ExperimentMethod(StrEnum):
    DIRECT = "direct_llm"
    VANILLA = "vanilla_rag"
    METADATA = "metadata_aware_rag"
    AGENT = "contextguard_agent"


class MeteredModel:
    origin = ModelOrigin.LIVE

    def __init__(
        self, journal: Journal, attempt_id: int, settings: LLMSettings, deadline: float, *, multiple=False,
    ) -> None:
        self.journal, self.attempt_id = journal, attempt_id
        self.settings, self.deadline = settings, deadline
        self.response: LLMResponse | None = None
        self.replayed = False
        self.multiple = multiple
        self.sequence = 0
        self.stop_reason: str | None = None

    def complete(self, request: LLMRequest) -> LLMResponse:
        remaining = self.deadline - perf_counter()
        if remaining <= 0:
            raise ModelError(ModelErrorCode.TIMEOUT)
        index = self.sequence
        try:
            cached = self.journal.reserve(
                self.attempt_id, request, request_index=index, replay=not self.multiple,
            )
        except Pause as exc:
            if not self.multiple:
                raise
            self.stop_reason = str(exc)
            raise ModelError(ModelErrorCode.REQUEST_BUDGET) from None
        if cached is not None:
            check_origins(True, {cached.origin})
            self.response, self.replayed = cached, True
            return cached
        self.sequence += 1
        settings = self.settings.model_copy(update={
            "timeout_seconds": min(remaining, self.settings.timeout_seconds),
            "max_retries": 0,
        })
        try:
            with OpenAICompatibleLLMProvider(settings) as provider:
                check_origins(True, {provider.origin})
                response = provider.complete(request)
                check_origins(True, {response.origin})
        except ModelError as exc:
            self.journal.finish_request(self.attempt_id, exc.code, status_code=exc.status_code, request_index=index)
            if exc.status_code in {401, 403}:
                self.journal.paused = "provider_authentication_or_access_error"
            raise
        self.response = response
        recorded = response.model_copy(update={"content": "[omitted]"}) if self.multiple else response
        if self.journal.finish_request(
            self.attempt_id, "response", response=recorded, request_index=index,
        ) != "response":
            if not self.multiple:
                raise Pause("model_version_mismatch")
            self.stop_reason = "model_version_mismatch"
            raise ModelError(ModelErrorCode.REQUEST_BUDGET)
        return response


class ExperimentRunner:
    """Own one read-only opened index per snapshot for the lifetime of the workers."""

    def __init__(self, settings, generation: BaselineConfig, trace: JSONLTraceRecorder, journal: Journal):
        self.settings, self.generation, self.trace, self.journal = settings, generation, trace, journal
        self.resources: dict[str, dict] = {}
        self.index_info: dict[str, dict] = {}
        self.agent_snapshots: dict[str, SnapshotResources] = {}
        self.knowledge = None

    def prepare(self, stack: ExitStack, methods, knowledge, embedding, snapshots) -> None:
        if set(methods) == {BaselineStrategy.DIRECT}:
            return
        check_origins(True, {embedding.origin})
        self.knowledge = knowledge
        knowledge.publish()
        for sid in snapshots:
            corpus = knowledge.corpus(sid)
            path = knowledge.index_path(sid)
            dense = stack.enter_context(DenseIndex(path, embedding))
            if not (path / "contextguard-index.json").is_file():
                dense.build(corpus)
            info = dense.info(sid, content_id=corpus.content_id)
            inputs = {"corpus": corpus, "dense": dense, "policy": knowledge.policy}
            index = {"dense": info.index_version, "corpus": corpus.content_id, "sparse": None}
            if BaselineStrategy.METADATA in methods or ExperimentMethod.AGENT in methods:
                sparse = BM25Index(corpus)
                inputs["metadata"] = MetadataAwareRetriever(corpus, dense=dense, sparse=sparse)
                index["sparse"] = sparse.version(sid, content_id=corpus.content_id)
                self.agent_snapshots[sid] = SnapshotResources(corpus, dense, sparse, inputs["metadata"])
            self.resources[sid] = inputs
            self.index_info[sid] = index

    def attempt(self, method: ExperimentMethod | BaselineStrategy, item: ExperimentCase, timeout: float) -> dict:
        case = item.case
        attempt_id = self.journal.start(method, case.case_id)
        began = perf_counter()
        agent = method == ExperimentMethod.AGENT
        model = MeteredModel(self.journal, attempt_id, self.settings, began + timeout, multiple=agent)
        result = {"observation": None, "error": None, "detail": None, "retryable": False,
                  "actual_model": None, "finish_reason": None, "retrieval": None,
                  "unknown_citation_labels": [], "replayed_response": False}
        try:
            if agent:
                self.observe_agent(item, model, result, timeout)
            else:
                self.observe(method, item, model, result)
        except Pause as exc:
            reason = str(exc)
            result.update(error="model_failure" if reason == "model_version_mismatch" else "paused",
                          detail=reason)
        except BackendError:
            result.update(error="retrieval_failure" if model.response is None else "observability_failure",
                          detail="backend")
        result["latency_ms"] = (perf_counter() - began) * 1000
        if result["latency_ms"] > timeout * 1000 and result["error"] is None and not model.replayed:
            result.update(error="model_failure", detail="case_deadline_exceeded")
        result["attempt_id"] = attempt_id
        self.journal.finish(attempt_id, result)
        return result

    def observe_agent(self, item: ExperimentCase, model: MeteredModel, result: dict, timeout: float) -> None:
        app = AgentApplication(
            self.knowledge, self.agent_snapshots, model, self.trace, config=RuntimeConfig(
                automatic_single_actions=True, max_steps=10,
                max_answer_tokens=self.generation.max_completion_tokens, top_k=self.generation.top_k,
                temperature=self.generation.temperature or 0, session_timeout_seconds=timeout,
            ),
        )
        runner = AgentEvaluationRunner(app)
        try:
            check_origins(True, runner.configured_origins)
            observation = runner.run(item.request(), snapshot_id=item.case.knowledge_snapshot_id, timeout_seconds=timeout)
        finally:
            app.close()
        check_origins(True, observation.model_origins | observation.response.model_origins)
        turn = runner.last_turn
        result.update(
            observation=observation.model_dump(mode="json"), actual_model=model.response.model if model.response else None,
            finish_reason=model.response.finish_reason if model.response else None,
            model_calls=turn.model_calls, measured_requests=model.sequence, model_ms=turn.model_ms,
            retrieval_ms=turn.retrieval_ms, harness_ms=turn.harness_ms, calls_without_usage=turn.missing_usage_calls,
        )
        if model.stop_reason:
            result.update(error="paused", detail=model.stop_reason)
        elif observation.error_code:
            reason = turn.response.metadata["reason"]
            status = self.journal.request_for(model.attempt_id)
            status_code = status["status_code"] if status is not None else None
            result.update(
                error="model_failure" if observation.error_code in {"timeout", "model_error"} else "retrieval_failure",
                detail=reason, status_code=status_code,
                retryable=observation.error_code == "timeout" or status_code in RETRY_HTTP,
            )

    def observe(self, method, item: ExperimentCase, model: MeteredModel, result: dict) -> None:
        case = item.case
        rag = method != BaselineStrategy.DIRECT
        inputs = self.resources[case.knowledge_snapshot_id] if rag else {}
        run = BaselineRunner(model, config=self.generation, **inputs).run(
            item.request(), strategy=method, include_history="historical" in case.tags, formal=True,
        )
        traces = self.trace
        trace_id = uuid4().hex
        evidence_map = ({chunk.evidence_id: chunk.knowledge_id for chunk in inputs["corpus"].chunks.values()}
                        if run.retrieval is not None else {})
        obs = project_baseline_run(run, case.knowledge_snapshot_id, trace_id, evidence_map, traces, model.origin)
        check_origins(True, obs.model_origins | obs.response.model_origins)
        if not rag or run.retrieval is None:
            obs = obs.model_copy(update={"retrieval_steps": None})
        result.update(observation=obs.model_dump(mode="json"), actual_model=run.model,
                      finish_reason=model.response.finish_reason if model.response else None,
                      replayed_response=model.replayed)
        if run.retrieval is not None:
            retrieval = run.retrieval
            ranked = sorted((r for r in retrieval.candidates if r.result_rank is not None),
                            key=lambda r: r.result_rank)
            seen = {rank.evidence_id for rank in ranked}
            obs = obs.model_copy(update={"evidence_excerpts": {
                item.evidence_id: item.text for item in inputs["corpus"].chunks.values()
                if item.evidence_id in seen
            }})
            result["observation"] = obs.model_dump(mode="json")
            result["retrieval"] = {
                "strategy": retrieval.strategy, "dense_index_version": retrieval.dense_index_version,
                "sparse_index_version": retrieval.sparse_index_version,
                "rrf": asdict(retrieval.rrf_config) if retrieval.rrf_config else None,
                "latency_ms": retrieval.duration_ms,
                "evidence": [{"label": f"E{r.result_rank}", "evidence_id": r.evidence_id,
                              "knowledge_id": evidence_map[r.evidence_id], "eligibility": r.eligibility}
                             for r in ranked],
            }
            valid = {entry["label"] for entry in result["retrieval"]["evidence"]}
            result["unknown_citation_labels"] = sorted(set(CITATION_LABEL.findall(run.answer or "")) - valid)
            if result["unknown_citation_labels"]:
                result.update(error="parse_failure", detail="unbound_citation_label", retryable=True)
        if run.status == BaselineStatus.ERROR:
            code = run.error_code
            if run.llm_duration_ms is None:
                result.update(error="retrieval_failure", detail=code)
            else:
                request = self.journal.request_for(model.attempt_id)
                status = request["status_code"] if request is not None else None
                retryable = status in RETRY_HTTP or code in {ModelErrorCode.TIMEOUT, ModelErrorCode.TRANSPORT}
                result.update(error="parse_failure" if code == ModelErrorCode.INVALID_RESPONSE else "model_failure",
                              detail=code, status_code=status, retryable=retryable)
