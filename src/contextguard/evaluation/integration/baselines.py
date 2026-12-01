"""Bind the three baseline strategies to the shared evaluation runner."""

from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack
from datetime import UTC, datetime
from time import perf_counter
from uuid import uuid4

from contextguard.contracts import (
    LLMProvider, LLMRequest, LLMResponse, ModelErrorCode, ModelOrigin, QueryRequest,
    ResponseStatus, TraceErrorCode, TraceEvent, TraceRecorder,
)
from contextguard.evaluation import Observation, ObservedResponse
from contextguard.retrieval import BM25Index, DenseIndex, MetadataAwareRetriever, SearchEmbeddingProvider
from contextguard.retrieval.baselines import BaselineRun, BaselineRunner, BaselineStatus, BaselineStrategy

from .knowledge import BenchmarkKnowledge


LLMFactory = Callable[[float], AbstractContextManager[LLMProvider]]


class DeadlineModel:
    def __init__(self, factory: LLMFactory, origin: ModelOrigin, deadline: float) -> None:
        self.origin = origin
        self._factory = factory
        self._deadline = deadline

    def complete(self, request: LLMRequest) -> LLMResponse:
        remaining = self._deadline - perf_counter()
        if remaining <= 0:
            raise TimeoutError("baseline deadline reached before model call")
        with self._factory(remaining) as provider:
            return provider.complete(request)


class BaselineEvaluationRunner:
    def __init__(
        self, knowledge: BenchmarkKnowledge, embedding: SearchEmbeddingProvider,
        llm_factory: LLMFactory, llm_origin: ModelOrigin, strategy: BaselineStrategy,
        traces: TraceRecorder,
    ) -> None:
        self._knowledge = knowledge
        self._embedding = embedding
        self._factory = llm_factory
        self._origin = llm_origin
        self._strategy = strategy
        self._traces = traces

    @property
    def configured_origins(self) -> frozenset[ModelOrigin]:
        if self._strategy == BaselineStrategy.DIRECT:
            return frozenset({self._origin})
        return frozenset({self._origin, self._embedding.origin})

    def run(self, request: QueryRequest, *, snapshot_id: str, timeout_seconds: float) -> Observation:
        deadline = perf_counter() + timeout_seconds
        trace_id = uuid4().hex
        evidence_map: dict[str, str] = {}
        with ExitStack() as resources:
            inputs = {}
            if self._strategy != BaselineStrategy.DIRECT:
                corpus = self._knowledge.corpus(snapshot_id)
                dense = resources.enter_context(
                    DenseIndex(self._knowledge.index_path(snapshot_id), self._embedding)
                )
                dense.info(snapshot_id, content_id=corpus.content_id)
                inputs.update(policy=self._knowledge.policy, corpus=corpus, dense=dense)
                if self._strategy == BaselineStrategy.METADATA:
                    inputs["metadata"] = MetadataAwareRetriever(
                        corpus, dense=dense, sparse=BM25Index(corpus),
                    )
                evidence_map = {chunk.evidence_id: chunk.knowledge_id for chunk in corpus.chunks.values()}
            else:
                self._knowledge.verify(snapshot_id)
            model = DeadlineModel(self._factory, self._origin, deadline)
            run = BaselineRunner(model, **inputs).run(request, strategy=self._strategy)
        return project_baseline_run(run, snapshot_id, trace_id, evidence_map, self._traces, self._origin)


def project_baseline_run(
    run: BaselineRun, snapshot_id: str, trace_id: str, evidence_map: dict[str, str],
    traces: TraceRecorder, origin: ModelOrigin,
) -> Observation:
    status = {
        BaselineStatus.COMPLETED: ResponseStatus.ANSWERED,
        BaselineStatus.ACCESS_DENIED: ResponseStatus.ACCESS_DENIED,
        BaselineStatus.ERROR: ResponseStatus.ERROR,
    }[run.status]
    retrieved = ()
    if run.retrieval is not None:
        retrieved = tuple(
            item.evidence_id for item in run.retrieval.candidates if item.result_rank is not None
        )
        traces.record(TraceEvent(
            trace_id=trace_id, step_id="retrieve", event_type="retrieval",
            timestamp=datetime.now(UTC), duration_ms=run.retrieval.duration_ms,
            output_summary={"evidence_ids": retrieved, "item_count": len(retrieved)},
            metadata={"model_origin": run.retrieval.embedding_origin},
        ))
    origins = run.model_origins
    if run.retrieval is not None and run.retrieval.embedding_origin is not None:
        origins |= {run.retrieval.embedding_origin}
    if run.llm_duration_ms is not None:
        traces.record(TraceEvent(
            trace_id=trace_id, step_id="completion", event_type="model_call",
            timestamp=datetime.now(UTC), duration_ms=run.llm_duration_ms,
            output_summary={"status": status},
            metadata={
                "token_usage": run.token_usage, "model_origin": origin,
                "error_code": run.error_code,
            },
        ))
    elif run.error_code is not None:
        code = TraceErrorCode(run.error_code)
        traces.record(TraceEvent(
            trace_id=trace_id, step_id="failure", event_type="error",
            timestamp=datetime.now(UTC), duration_ms=run.duration_ms,
            output_summary={"status": status}, metadata={"error_code": code},
        ))
    error_code = None
    if run.status == BaselineStatus.ERROR:
        if run.error_code == ModelErrorCode.TIMEOUT:
            error_code = "timeout"
        else:
            error_code = "model_error" if run.llm_duration_ms is not None else "backend_error"
    return Observation(
        response=ObservedResponse(
            status=status, answer=run.answer, citations=run.citations,
            trace_id=trace_id, model_origins=run.model_origins,
        ),
        snapshot_id=snapshot_id, resolved_project_ids=run.resolved_project_ids,
        retrieval_steps=(retrieved,) if run.retrieval is not None else (),
        evidence_map={key: evidence_map[key] for key in retrieved},
        token_usage=run.token_usage, model_origins=origins, error_code=error_code,
    )
