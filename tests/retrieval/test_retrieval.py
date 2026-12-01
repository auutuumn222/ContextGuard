from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from contextguard.contracts import (
    AccessDenied, BackendError, EvidenceEligibility, IngestionResult, KnowledgeRecord, ModelOrigin,
    RecordNotFound, RetrievalRequest, UserContext,
)
from contextguard.retrieval import (
    BGEEmbeddingProvider, BM25Index, DenseIndex, EmbeddingLoadError, EmbeddingSettings,
    MetadataAwareRetriever, RRFConfig, RepositoryPermissionPolicy, SearchHit, SnapshotCorpus,
    Strategy, reciprocal_rank_fusion,
)

NOW = datetime(2026, 12, 1, tzinfo=UTC)


class FakeRepository:
    def __init__(self, records):
        self.snapshots = {"s1": tuple(records)}
        self.operations = {}

    def get(self, knowledge_id, *, snapshot_id):
        for record in self.list_records(snapshot_id=snapshot_id):
            if record.knowledge_id == knowledge_id:
                return record
        raise RecordNotFound("Unknown fake record")

    def list_records(self, *, snapshot_id):
        try:
            return self.snapshots[snapshot_id]
        except KeyError:
            raise RecordNotFound("Unknown fake snapshot") from None

    def apply(self, *, operation_id, records):
        from contextguard.contracts import WriteConflict

        records = tuple(records)
        if operation_id in self.operations:
            old_records, result = self.operations[operation_id]
            if old_records != records:
                raise WriteConflict("Fake operation replay differs")
            return result
        snapshot_id = f"s{len(self.snapshots) + 1}"
        result = IngestionResult(snapshot_id=snapshot_id, knowledge_ids=[r.knowledge_id for r in records])
        merged = {r.knowledge_id: r for r in self.snapshots[f"s{len(self.snapshots)}"]}
        merged.update({r.knowledge_id: r for r in records})
        self.snapshots[snapshot_id] = tuple(merged.values())
        self.operations[operation_id] = (records, result)
        return result


class FakeEmbedding:
    model_name = "fake-lexical"
    dimension = 3
    fingerprint = "fake-lexical-v1"
    origin = ModelOrigin.FAKE

    def embed(self, texts):
        return tuple(self.embed_query(text) for text in texts)

    def embed_query(self, query):
        return (1, query.count("报销"), query.count("会议"))


def record(key, text, *, project="a", roles=("staff",), status="active", start=None, end=None):
    return KnowledgeRecord(
        knowledge_id=key, document_id=key, project_id=project, scope="project" if project else "global",
        topic="office", title=key, content=text, version="1", status=status,
        effective_from=start or NOW - timedelta(days=10), effective_to=end,
        source_type="fixture", source_uri=f"fixture://{key}", authority_level=1,
        allowed_roles=roles, created_at=NOW, updated_at=NOW,
    )


@pytest.fixture
def repository():
    return FakeRepository((
        record("a-rule", "出差报销需要提交交通凭证"),
        record("a-conflict", "报销规则允许使用补充说明"),
        record("global", "报销发票应保存", project=None),
        record("other", "报销", project="b"),
        record("forbidden", "报销", project="c"),
        record("private", "报销", roles=("finance",)),
        record("global-private", "报销", project=None, roles=()),
        record("old", "报销", status="superseded", end=NOW),
        record("pending", "报销", status="pending", start=NOW),
        record("revoked", "报销", status="revoked"),
        record("future", "报销", start=NOW + timedelta(days=1)),
        record("expired", "报销", end=NOW),
    ))


def proposal(query="报销", **kwargs):
    identity = UserContext(
        user_id="staff-1", role="staff", allowed_projects={"a", "b"},
        current_project="a", session_id="phase1b",
    )
    fields = dict(query=query, project_ids={"a"}, as_of=NOW, top_k=25, user_context=identity)
    return RetrievalRequest(**(fields | kwargs))


def authorize(repository, query="报销", **kwargs):
    return RepositoryPermissionPolicy(repository).authorize(
        proposal(query=query, **kwargs), request_id="r1", snapshot_id="s1",
    )


def test_embedding_cache_lazy_batch_prefix_and_errors(monkeypatch):
    settings = EmbeddingSettings(dimension=2, cache_entries=2, query_prefix="Q:")
    provider = BGEEmbeddingProvider(settings)
    loads, batches = [], []

    class Stub:
        def encode(self, texts, **kwargs):
            batches.append(texts)
            return [(3, 4) for _ in texts]

    def load():
        loads.append(True)
        return Stub()

    monkeypatch.setattr(provider, "_load_model", load)
    assert provider.embed(()) == ()
    assert loads == []
    assert provider.embed(("出差", "报销", "出差")) == ((0.6, 0.8),) * 3
    assert provider.embed_query("报销") == (0.6, 0.8)
    assert provider.embed_query("报销") == (0.6, 0.8)
    assert batches == [["出差", "报销"], ["Q:报销"]]
    assert provider.cache_info().entries == 2
    assert provider.cache_info().hits == 2
    assert len(loads) == 1

    def fail():
        raise OSError("sensitive backend details")

    failing = BGEEmbeddingProvider(settings)
    monkeypatch.setattr(failing, "_load_model", fail)
    with pytest.raises(EmbeddingLoadError, match=r"load failed \(OSError\)"):
        failing.embed(("测试",))


def test_rrf_rank_formula_dedup_and_top_k():
    dense = [SearchHit("b", "b", 0.1), SearchHit("b", "b", 0.1), SearchHit("a", "a", 0.2)]
    sparse = [SearchHit("a", "a", 100), SearchHit("c", "c", 80)]
    hits = reciprocal_rank_fusion(dense, sparse, k=2, top_k=99)
    assert [hit.chunk_id for hit in hits] == ["a", "b", "c"]
    assert (hits[0].dense_rank, hits[0].sparse_rank) == (2, 1)
    assert hits[0].fusion_score == pytest.approx(1 / 4 + 1 / 3)
    assert reciprocal_rank_fusion(dense, sparse, k=2, top_k=0) == ()
    assert reciprocal_rank_fusion(dense, sparse, k=2, top_k=1) == hits[:1]
    assert reciprocal_rank_fusion(dense[:1], sparse[:1], top_k=2)[0].chunk_id == "a"


def test_dense_persistence_and_authorized_top_k(tmp_path, repository):
    pytest.importorskip("qdrant_client")
    corpus = SnapshotCorpus(repository, "s1")
    allowed = frozenset({"a-rule", "a-conflict"})
    with DenseIndex(tmp_path / "qdrant", FakeEmbedding()) as dense:
        built = dense.build(corpus)
        options = dict(snapshot_id="s1", candidate_ids=allowed, content_id=corpus.content_id)
        info, hits = dense.search("报销", top_k=10, **options)
        assert info == built
        assert {hit.knowledge_id for hit in hits} == allowed
        assert hits[0].score == pytest.approx(1)
        assert dense.search("报销", top_k=1, **options)[1] == hits[:1]
        assert dense.search("报销", top_k=0, **options)[1] == ()
        assert dense.search(" ", top_k=3, **options)[1] == ()
    with DenseIndex(tmp_path / "qdrant", FakeEmbedding()) as dense:
        reopened_info, reopened_hits = dense.search("报销", top_k=10, **options)
        assert reopened_info == info
        assert [hit.chunk_id for hit in reopened_hits] == [hit.chunk_id for hit in hits]
        assert [hit.score for hit in reopened_hits] == pytest.approx([hit.score for hit in hits], abs=1e-6)
        with pytest.raises(BackendError, match="corpus mismatch"):
            dense.info("s1", content_id="wrong")
    different = FakeEmbedding()
    different.fingerprint = "different-provider"
    with DenseIndex(tmp_path / "qdrant", different) as dense:
        with pytest.raises(BackendError, match="configuration mismatch"):
            dense.info("s1")


def test_update_invalidates_old_snapshot_and_deletes_revoked(tmp_path, repository):
    pytest.importorskip("qdrant_client")
    initial = SnapshotCorpus(repository, "s1")
    new_snapshot = repository.apply(
        operation_id="publish",
        records=[record("a-v2", "办公室报销"), record("a-rule", "报销", status="revoked")],
    ).snapshot_id
    new = SnapshotCorpus(repository, new_snapshot)
    with DenseIndex(tmp_path / "qdrant", FakeEmbedding()) as dense:
        old_info = dense.build(initial)
        new_info = dense.update(new, previous_snapshot_id="s1")
        assert new_info.index_version != old_info.index_version
        assert new_info.content_id == new.content_id
        with pytest.raises(BackendError, match="snapshot"):
            dense.info("s1")
        _, hits = dense.search(
            "报销", snapshot_id=new_snapshot, candidate_ids=frozenset({"a-rule", "a-v2"}), top_k=5,
        )
        assert [hit.knowledge_id for hit in hits] == ["a-v2"]
        chunk = next(chunk for chunk in new.chunks.values() if chunk.knowledge_id == "a-v2")
        revised = dense.apply_changes(
            snapshot_id="s3", previous_snapshot_id=new_snapshot,
            upserts=[replace(chunk, text="会议通知")],
        )
        assert revised.content_id != new.content_id
        _, changed = dense.search(
            "会议", snapshot_id="s3", candidate_ids=frozenset({"a-v2"}), top_k=5,
        )
        assert changed[0].chunk_id == chunk.chunk_id
        assert changed[0].score == pytest.approx(1)
        dense.apply_changes(snapshot_id="s4", previous_snapshot_id="s3", delete_chunk_ids=[chunk.chunk_id])
        assert dense.search("报销", snapshot_id="s4", candidate_ids=frozenset({"a-v2"}), top_k=5)[1] == ()


def test_dense_interrupted_write_fails_closed_and_rebuild_recovers(tmp_path, repository, monkeypatch):
    pytest.importorskip("qdrant_client")
    corpus = SnapshotCorpus(repository, "s1")
    provider = FakeEmbedding()
    with DenseIndex(tmp_path / "qdrant", provider) as dense:
        info = dense.build(corpus)

        def fail(texts):
            raise BackendError("test encoding failure")

        with monkeypatch.context() as patch:
            patch.setattr(provider, "embed", fail)
            with pytest.raises(BackendError, match="test encoding failure"):
                dense.build(corpus)
            with pytest.raises(BackendError, match="unavailable"):
                dense.info("s1")
        assert dense.build(corpus) == info


def test_chinese_bm25_scope_and_scoped_statistics(repository):
    pytest.importorskip("jieba")
    corpus = SnapshotCorpus(repository, "s1")
    index = BM25Index(corpus)
    options = dict(snapshot_id="s1", candidate_ids=frozenset({"a-rule"}), top_k=5)
    hits = index.search("差旅报销凭证", **options)
    assert [hit.knowledge_id for hit in hits] == ["a-rule"]
    assert hits[0].score > 0
    isolated = SnapshotCorpus(FakeRepository([repository.get("a-rule", snapshot_id="s1")]), "s1")
    assert BM25Index(isolated).search("差旅报销凭证", **options) == hits
    assert index.search("   ", **options) == ()
    assert index.search("草坪", **options) == ()
    with pytest.raises(BackendError, match="snapshot"):
        index.search("报销", **(options | {"snapshot_id": "s2"}))


def test_permissions_and_history(repository):
    pytest.importorskip("jieba")
    with pytest.raises(AccessDenied):
        authorize(repository, project_ids={"a", "c"})
    grant = authorize(repository)
    assert "global" in grant.candidate_knowledge_ids
    assert not {"other", "forbidden", "private", "global-private"} & grant.candidate_knowledge_ids
    assert authorize(repository, project_ids=set()).candidate_knowledge_ids == {"global"}
    corpus = SnapshotCorpus(repository, "s1")
    retriever = MetadataAwareRetriever(corpus, sparse=BM25Index(corpus), strategy=Strategy.SPARSE)
    current, run = retriever.retrieve_with_run(grant)
    assert {e.knowledge_id for e in current.evidence} == {"a-rule", "a-conflict", "global"}
    assert all(e.eligibility == EvidenceEligibility.CURRENT_RULE for e in current.evidence)
    assert run.excluded_summary.model_dump() == dict(
        revoked=1, pending_disabled=1, history_disabled=1, outside_effective_interval=2,
    )
    assert run.query == "报销"
    assert run.index_version

    yesterday = retriever.retrieve(authorize(
        repository, as_of=NOW - timedelta(seconds=1), include_history=True, include_pending=True,
    ))
    yesterday_rules = {e.knowledge_id: e.eligibility for e in yesterday.evidence}
    assert yesterday_rules["old"] == EvidenceEligibility.HISTORICAL_RULE
    assert "pending" not in yesterday_rules
    boundary = retriever.retrieve(authorize(repository, include_history=True, include_pending=True))
    eligibility = {e.knowledge_id: e.eligibility for e in boundary.evidence}
    assert eligibility["old"] == EvidenceEligibility.HISTORICAL_BACKGROUND
    assert eligibility["pending"] == EvidenceEligibility.PENDING_BACKGROUND
    assert "future" not in eligibility and "revoked" not in eligibility
    assert boundary.evidence[0].eligibility == EvidenceEligibility.HISTORICAL_RULE


def test_authority_breaks_score_ties_without_collapsing_conflicts():
    pytest.importorskip("jieba")
    low = record("lower", "报销期限")
    high = record("higher", "报销期限").model_copy(update={"authority_level": 5})
    repository = FakeRepository([low, high])
    corpus = SnapshotCorpus(repository, "s1")
    retriever = MetadataAwareRetriever(corpus, sparse=BM25Index(corpus), strategy=Strategy.SPARSE)
    result = retriever.retrieve(authorize(repository))
    assert [e.knowledge_id for e in result.evidence] == ["higher", "lower"]
    assert result.evidence[0].retrieval_score == result.evidence[1].retrieval_score


def test_hybrid_trace_and_formal_rules_priority_at_narrow_depth(tmp_path, repository):
    pytest.importorskip("jieba")
    pytest.importorskip("qdrant_client")
    corpus = SnapshotCorpus(repository, "s1")
    with DenseIndex(tmp_path / "qdrant", FakeEmbedding()) as dense:
        dense.build(corpus)
        retriever = MetadataAwareRetriever(
            corpus, dense=dense, sparse=BM25Index(corpus),
            rrf=RRFConfig(k=10, dense_candidates=1, sparse_candidates=1),
        )
        result, run = retriever.retrieve_with_run(authorize(repository, top_k=1, include_pending=True))
        assert len(result.evidence) == 1
        assert result.evidence[0].eligibility == EvidenceEligibility.CURRENT_RULE
        assert run.embedding_origin == ModelOrigin.FAKE
        assert run.dense_index_version and run.sparse_index_version
        assert {c.evidence_id for c in run.candidates if c.result_rank == 1} == {result.evidence[0].evidence_id}
        assert any(c.ranking.fusion_score and c.ranking.dense_rank and c.ranking.sparse_rank for c in run.candidates)
        assert any(c.eligibility == EvidenceEligibility.PENDING_BACKGROUND for c in run.candidates)


def test_empty_input_or_candidates_without_accessing_index(tmp_path, repository):
    pytest.importorskip("qdrant_client")
    corpus = SnapshotCorpus(repository, "s1")
    with pytest.raises(ValidationError):
        proposal(query="  ")
    with DenseIndex(tmp_path / "unbuilt", FakeEmbedding()) as dense:
        retriever = MetadataAwareRetriever(corpus, dense=dense, strategy=Strategy.DENSE)
        grant = authorize(repository)
        assert retriever.retrieve(replace(grant, query=" ")).evidence == ()
        result, run = retriever.retrieve_with_run(replace(grant, candidate_knowledge_ids=frozenset()))
        assert result.evidence == () and run.candidates == () and run.index_version is None
        with pytest.raises(BackendError, match="unavailable"):
            retriever.retrieve(grant)
