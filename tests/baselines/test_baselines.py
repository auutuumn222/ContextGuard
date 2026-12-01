import json
from datetime import UTC, datetime, timedelta

import pytest

from contextguard.retrieval.baselines import BaselineConfig, BaselineRunner, BaselineStatus, BaselineStrategy
from contextguard.contracts import (
    KnowledgeRecord, LLMResponse, ModelError, ModelErrorCode, ModelOrigin, QueryRequest,
    RecordNotFound, TokenUsage, UserContext,
)
from contextguard.retrieval import BM25Index, DenseIndex, MetadataAwareRetriever, RepositoryPermissionPolicy, SnapshotCorpus

NOW = datetime(2026, 12, 1, tzinfo=UTC)


class FakeRepository:
    def __init__(self, records):
        self.records = tuple(records)

    def list_records(self, *, snapshot_id):
        if snapshot_id != "fixed":
            raise RecordNotFound("Unknown test snapshot")
        return self.records

    def get(self, knowledge_id, *, snapshot_id):
        for record in self.list_records(snapshot_id=snapshot_id):
            if record.knowledge_id == knowledge_id:
                return record
        raise RecordNotFound("Unknown test record")

    def apply(self, *, operation_id, records):
        raise NotImplementedError("Read-only fixture")


class FakeEmbedding:
    model_name = "fake"
    fingerprint = "fixture-fake-v1"
    dimension = 2
    origin = ModelOrigin.FAKE

    def embed(self, texts):
        return tuple((1, 1) for _ in texts)

    def embed_query(self, query):
        return (1, 1)


class RecordingLLM:
    origin = ModelOrigin.FAKE

    def __init__(self):
        self.requests = []

    def complete(self, request):
        self.requests.append(request)
        return LLMResponse(
            content="示例回答 [E1] [E999] [E1]", model="fixture", origin=self.origin,
            usage=TokenUsage(prompt_tokens=12, completion_tokens=3, total_tokens=15),
        )


@pytest.fixture
def request_data():
    return QueryRequest(
        query_id="query-1", query="如何报销？",
        user_context=UserContext(
            user_id="fixture", role="staff", allowed_projects={"a", "b"},
            current_project="a", session_id="test",
        ),
        as_of=NOW,
        conversation_history=[{"role": "user", "content": "别的历史问题"}],
    )


def record(key, *, project="a", role="staff", status="active", end=None):
    return KnowledgeRecord(
        knowledge_id=key, document_id=key, title=key, topic="报销", content=f"报销参考-{key}",
        version="2", project_id=project, scope="project" if project else "global",
        allowed_roles={role}, status=status, effective_from=NOW - timedelta(days=10),
        effective_to=end, source_type="fixture", source_uri=f"fixture://{key}",
        authority_level=1, created_at=NOW, updated_at=NOW,
    )


@pytest.fixture
def fixture_indexes(tmp_path):
    pytest.importorskip("qdrant_client")
    pytest.importorskip("jieba")
    repository = FakeRepository([
        record("current"), record("old", status="superseded", end=NOW),
        record("pending", status="pending"), record("revoked", status="revoked"),
        record("secondary", project="b"), record("forbidden", project="c"),
        record("private", role="finance"), record("global", project=None),
    ])
    corpus = SnapshotCorpus(repository, "fixed")
    with DenseIndex(tmp_path / "index", FakeEmbedding()) as dense:
        dense.build(corpus)
        yield dict(
            policy=RepositoryPermissionPolicy(repository), corpus=corpus, dense=dense,
            metadata=MetadataAwareRetriever(corpus, dense=dense, sparse=BM25Index(corpus)),
        )


def test_three_baselines_share_call_interface_and_generation_config(request_data, fixture_indexes):
    provider = RecordingLLM()
    config = BaselineConfig(top_k=20, temperature=0.3, max_completion_tokens=100)
    runner = BaselineRunner(provider, config=config, **fixture_indexes)
    results = {strategy: runner.run(request_data, strategy=strategy) for strategy in BaselineStrategy}
    assert all(result.status == BaselineStatus.COMPLETED for result in results.values())
    assert all(result.token_usage.total_tokens == 15 for result in results.values())
    assert all(result.llm_duration_ms >= 0 for result in results.values())
    assert all(result.model_origins == {ModelOrigin.FAKE} for result in results.values())
    direct, vanilla, metadata = provider.requests
    assert len(provider.requests) == 3
    assert all(req.temperature == 0.3 and req.max_completion_tokens == 100 for req in provider.requests)
    assert direct.messages[1].content == request_data.query
    assert vanilla.messages[0].content.startswith(direct.messages[0].content)
    assert metadata.messages[0].content.startswith(direct.messages[0].content)
    assert results[BaselineStrategy.DIRECT].retrieval is None
    assert results[BaselineStrategy.DIRECT].citations == ()

    vanilla_refs = json.loads(vanilla.messages[1].content)["references"]
    metadata_refs = json.loads(metadata.messages[1].content)["references"]
    assert {reference["text"] for reference in vanilla_refs} == {
        "报销参考-current", "报销参考-old", "报销参考-pending", "报销参考-secondary", "报销参考-global",
    }
    assert all(set(reference) == {"id", "text"} for reference in vanilla_refs)
    assert {reference["text"] for reference in metadata_refs} == {"报销参考-current", "报销参考-global"}
    assert all(reference["eligibility"] == "current_rule" for reference in metadata_refs)
    for strategy in (BaselineStrategy.VANILLA, BaselineStrategy.METADATA):
        result = results[strategy]
        assert len(result.citations) == 1
        assert result.retrieval.index_version
        assert result.retrieval.query == request_data.query
        assert result.citations[0].evidence_id == result.retrieval.candidates[0].evidence_id
        with pytest.raises(ValueError, match="Formal evaluation rejects fake"):
            result.require_formal_provenance()


def test_explicit_project_denial_never_calls_llm(request_data, fixture_indexes):
    provider = RecordingLLM()
    runner = BaselineRunner(provider, **fixture_indexes)
    for strategy in (BaselineStrategy.VANILLA, BaselineStrategy.METADATA):
        result = runner.run(request_data, strategy=strategy, project_ids=frozenset({"c"}))
        assert result.status == BaselineStatus.ACCESS_DENIED
        assert result.answer is None and result.citations == () and result.retrieval is None
    assert provider.requests == []


def test_rag_no_candidates_sends_an_empty_reference_list(request_data, fixture_indexes):
    provider = RecordingLLM()
    runner = BaselineRunner(provider, **fixture_indexes)
    request_data = request_data.model_copy(update={
        "user_context": request_data.user_context.model_copy(update={"role": "unlisted"}),
    })
    for strategy in (BaselineStrategy.VANILLA, BaselineStrategy.METADATA):
        result = runner.run(request_data, strategy=strategy)
        assert result.status == BaselineStatus.COMPLETED
        assert result.citations == () and result.retrieval.candidates == ()
        assert json.loads(provider.requests[-1].messages[1].content)["references"] == []


def test_direct_works_without_repository_and_records_failure(request_data):
    class TimeoutLLM(RecordingLLM):
        def complete(self, request):
            raise ModelError(ModelErrorCode.TIMEOUT)

    result = BaselineRunner(TimeoutLLM()).run(request_data, strategy=BaselineStrategy.DIRECT)
    assert result.status == BaselineStatus.ERROR and result.error_code == "timeout"
    assert result.answer is None and result.llm_duration_ms >= 0
    assert result.model_origins == {ModelOrigin.FAKE}


def test_formal_runs_reject_fake_embedding_before_call(request_data, fixture_indexes):
    provider = RecordingLLM()
    provider.origin = ModelOrigin.LIVE
    runner = BaselineRunner(provider, **fixture_indexes)
    for strategy in (BaselineStrategy.VANILLA, BaselineStrategy.METADATA):
        with pytest.raises(ValueError, match="Formal evaluation rejects fake"):
            runner.run(request_data, strategy=strategy, formal=True)
    assert provider.requests == []


def test_formal_runs_validate_observed_llm_origin(request_data):
    class MismatchedOrigin(RecordingLLM):
        origin = ModelOrigin.LIVE

        def complete(self, request):
            return LLMResponse(content="示例", model="fixture", origin=ModelOrigin.FAKE)

    with pytest.raises(ValueError, match="Formal evaluation rejects fake"):
        BaselineRunner(MismatchedOrigin()).run(request_data, strategy=BaselineStrategy.DIRECT, formal=True)
