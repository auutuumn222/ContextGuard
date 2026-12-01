"""Composition root and trusted process-local application entry point."""

from collections.abc import Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
import os
from pathlib import Path
import re
from threading import Lock
from time import perf_counter
from uuid import uuid4

from contextguard.contracts import (
    AccessDenied, AgentResponse, AuthorizedRetrievalRequest, LLMProvider, ModelError, ModelErrorCode,
    ModelOrigin, QueryRequest, RecordNotFound, TokenUsage, TraceEvent, TraceEventType, UserContext,
)
from contextguard.evaluation import Dataset
from contextguard.evaluation.integration.knowledge import BenchmarkKnowledge
from contextguard.harness.evidence import GovernedEvidenceEngine
from contextguard.harness.runtime import KnowledgeAgentRuntime, NativeOpenAICompatibleProvider, RuntimeConfig
from contextguard.harness.runtime.turn import ACTIVE_TURN
from contextguard.harness.session.store import new_session
from contextguard.models import LLMSettings
from contextguard.observability import JSONLTraceRecorder
from contextguard.retrieval import (
    BGEEmbeddingProvider, BM25Index, DenseIndex, EmbeddingSettings, MetadataAwareRetriever, SnapshotCorpus, Strategy,
)

V1_BASE_URL = "https://api-inference.modelscope.cn/v1"
V1_MODEL = "Qwen/Qwen3.5-35B-A3B"
BEIJING = timezone(timedelta(hours=8))
_DATE = re.compile(r"(?<!\d)(\d{4})[-年](\d{1,2})[-月](\d{1,2})日?(?!\d)")
_PRESETS = {
    "manager": ("project_manager", None),
    "maintainer": ("knowledge_maintainer", None),
    "merchant": ("operator", "merchant_growth"),
    "creator": ("operator", "creator_marketing"),
    "growth": ("operator", "user_growth"),
}


def v1_settings(env: Mapping[str, str] | None = None) -> LLMSettings:
    source = dict(os.environ if env is None else env)
    source.setdefault("CONTEXTGUARD_LLM_BASE_URL", V1_BASE_URL)
    source.setdefault("CONTEXTGUARD_LLM_MODEL", V1_MODEL)
    source.setdefault("CONTEXTGUARD_LLM_CHAT_TEMPLATE_ENABLE_THINKING", "false")
    settings = LLMSettings.from_env(source)
    if (
        str(settings.base_url).rstrip("/") != V1_BASE_URL or settings.model != V1_MODEL
        or settings.chat_template_enable_thinking is not False
    ):
        raise ModelError(ModelErrorCode.CONFIGURATION)
    return settings.model_copy(update={"max_retries": 0})


class RequestQuota:
    """A shared admission gate called immediately before each HTTP attempt."""

    def __init__(self, limit: int = 80, *, used: int = 0) -> None:
        if not 1 <= limit <= 80 or not 0 <= used <= limit:
            raise ValueError("Phase 2.4 request quota must be between 1 and 80")
        self.limit = limit
        self.used = used
        self._lock = Lock()

    def charge(self) -> None:
        with self._lock:
            if self.used >= self.limit:
                raise ModelError(ModelErrorCode.REQUEST_BUDGET)
            self.used += 1


@dataclass(frozen=True)
class SnapshotResources:
    corpus: SnapshotCorpus
    dense: DenseIndex
    sparse: BM25Index
    hybrid: MetadataAwareRetriever


def open_snapshot(stack: ExitStack, knowledge: BenchmarkKnowledge, embedding, snapshot_id: str) -> SnapshotResources:
    corpus = knowledge.corpus(snapshot_id)
    path = knowledge.index_path(snapshot_id)
    dense = stack.enter_context(DenseIndex(path, embedding))
    if not (path / "contextguard-index.json").is_file():
        dense.build(corpus)
    dense.info(snapshot_id, content_id=corpus.content_id)
    sparse = BM25Index(corpus)
    return SnapshotResources(corpus, dense, sparse, MetadataAwareRetriever(corpus, dense=dense, sparse=sparse))


class SnapshotRetriever:
    def __init__(self, resources: Mapping[str, SnapshotResources], *, sparse_only: bool = False) -> None:
        self._retrievers = {
            key: MetadataAwareRetriever(item.corpus, sparse=item.sparse, strategy=Strategy.SPARSE)
            if sparse_only else item.hybrid
            for key, item in resources.items()
        }

    def retrieve(self, request: AuthorizedRetrievalRequest):
        index = self._retrievers.get(request.knowledge_snapshot_id)
        if index is None:
            raise RecordNotFound("knowledge snapshot is unavailable")
        return index.retrieve(request)


class AuxiliaryModel:
    """Charge Evidence Engine requests to the same per-turn Runtime and transport gate."""

    def __init__(self, origin: ModelOrigin, label: str) -> None:
        self.origin = origin
        self._label = label

    def complete(self, request):
        turn = ACTIVE_TURN.get()
        if turn is None:
            raise ModelError(ModelErrorCode.CONFIGURATION)
        return turn.complete(request, label=self._label, inline=True)


@dataclass(frozen=True)
class TurnResult:
    response: AgentResponse
    trace: tuple[TraceEvent, ...]
    latency_ms: float
    model_ms: float
    retrieval_ms: float
    model_calls: int
    usage: TokenUsage | None
    missing_usage_calls: int

    @property
    def harness_ms(self) -> float:
        return max(0, self.latency_ms - self.model_ms - self.retrieval_ms)


def turn_result(response: AgentResponse, events: tuple[TraceEvent, ...], latency_ms: float) -> TurnResult:
    models = [event for event in events if event.event_type == TraceEventType.MODEL_CALL]
    usage = [event.metadata.token_usage for event in models if event.metadata.token_usage is not None]
    return TurnResult(
        response, events, latency_ms,
        sum(event.duration_ms or 0 for event in models),
        sum(event.duration_ms or 0 for event in events if event.event_type == TraceEventType.RETRIEVAL),
        len(models),
        TokenUsage(**{field: sum(getattr(item, field) for item in usage) for field in TokenUsage.model_fields})
        if usage else None,
        len(models) - len(usage),
    )


class AgentApplication:
    """Hold read-only indexes and a process-local identity-bound runtime."""

    def __init__(
        self, knowledge: BenchmarkKnowledge, snapshots: Mapping[str, SnapshotResources],
        provider: LLMProvider, trace: JSONLTraceRecorder, *, config: RuntimeConfig | None = None,
        action_mode="json", auxiliary_models: bool = True,
    ) -> None:
        self.knowledge = knowledge
        self.snapshots = snapshots
        self.trace = trace
        self.provider = provider
        self.runtime = KnowledgeAgentRuntime(
            provider=provider, permission_policy=knowledge.policy, retriever=SnapshotRetriever(snapshots),
            additional_retrievers={"sparse": SnapshotRetriever(snapshots, sparse_only=True)},
            evidence_engine=GovernedEvidenceEngine(
                knowledge.repository,
                conflict_model=AuxiliaryModel(provider.origin, "conflict_model") if auxiliary_models else None,
                verification_model=AuxiliaryModel(provider.origin, "verification_model") if auxiliary_models else None,
                max_semantic_conflict_calls=1,
            ),
            trace_recorder=trace, action_mode=action_mode,
            config=config or RuntimeConfig(
                automatic_single_actions=True, top_k=12, max_steps=10, max_answer_tokens=512,
            ),
        )

    def close(self) -> None:
        self.runtime.close(wait_for_workers=True)

    @property
    def presets(self) -> tuple[str, ...]:
        return tuple(_PRESETS)

    def demo_identity(self, preset: str, project: str | None) -> UserContext:
        if preset not in _PRESETS:
            raise AccessDenied("unknown demo identity")
        role, fixed_project = _PRESETS[preset]
        allowed = frozenset({fixed_project}) if fixed_project else self.knowledge.policy.rules.projects
        if project is not None and project not in allowed:
            raise AccessDenied("project is outside the demo identity's scope")
        return UserContext(
            user_id=f"demo-{preset}", session_id=uuid4().hex, role=role,
            allowed_projects=allowed, current_project=project,
        )

    def run(self, request: QueryRequest, snapshot_id: str, *, seed_history: bool = False) -> TurnResult:
        if snapshot_id not in self.snapshots:
            raise RecordNotFound("knowledge snapshot is unavailable")
        session = new_session(request.user_context, snapshot_id)
        if seed_history:
            session = session.model_copy(update={"conversation_history": request.conversation_history})
        began = perf_counter()
        response = self.runtime.run_in_session(request, session=session)
        latency = (perf_counter() - began) * 1000
        events = tuple(event for event in self.trace.read() if event.trace_id == response.trace_id)
        return turn_result(response, events, latency)

    def ask(self, identity: UserContext, snapshot_id: str, query: str, as_of: datetime) -> TurnResult:
        dates = set(_DATE.findall(query))
        if len(dates) == 1:
            year, month, day = map(int, next(iter(dates)))
            as_of = datetime(year, month, day, tzinfo=BEIJING).replace(hour=9)
        return self.run(QueryRequest(
            query_id=uuid4().hex, query=query, user_context=identity, as_of=as_of,
        ), snapshot_id)


@contextmanager
def create_application(
    data: Path, workspace: Path, *, trace_path: Path | None = None,
    provider: LLMProvider | None = None, offline: bool = False, quota: RequestQuota | None = None,
    config: RuntimeConfig | None = None, action_mode="json", auxiliary_models: bool = True,
):
    """Open V1 infrastructure once, close worker threads before releasing Qdrant and HTTP."""
    if offline != (provider is not None and provider.origin == ModelOrigin.FAKE):
        raise ValueError("offline mode requires an explicit fake provider")
    if provider is not None and not offline:
        raise ValueError("the production application owns its configured provider")
    dataset = Dataset(data)
    knowledge = BenchmarkKnowledge(dataset, workspace, cases=dataset.load("dev"))
    trace_path = trace_path or workspace / "agent.trace.jsonl"
    if trace_path.resolve().is_relative_to(data.resolve()):
        raise ValueError("trace path must be outside benchmark assets")
    with ExitStack() as stack:
        if provider is None:
            gate = quota if quota is not None else RequestQuota()
            provider = stack.enter_context(NativeOpenAICompatibleProvider(
                v1_settings(), request_gate=gate.charge,
            ))
        knowledge.publish()
        embedding = BGEEmbeddingProvider(EmbeddingSettings())
        snapshots = {key: open_snapshot(stack, knowledge, embedding, key) for key in knowledge.expected}
        app = AgentApplication(
            knowledge, snapshots, provider, JSONLTraceRecorder(trace_path),
            config=config, action_mode=action_mode, auxiliary_models=auxiliary_models,
        )
        stack.callback(app.close)
        yield app
