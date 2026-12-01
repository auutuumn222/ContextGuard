"""Isolated knowledge branches and snapshot-bound serving resources."""

import sqlite3
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from threading import Lock
from time import perf_counter
from uuid import uuid4

from contextguard.application import SnapshotResources
from contextguard.contracts import BackendError, KnowledgeRecord, PreparedSnapshot, RecordNotFound
from contextguard.knowledge import KnowledgeAccessRules, KnowledgePermissionPolicy, SQLiteKnowledgeRepository
from contextguard.retrieval import BM25Index, DenseIndex, MetadataAwareRetriever, SnapshotCorpus
from contextguard.retrieval.corpus import digest
from contextguard.retrieval.embedding import SearchEmbeddingProvider
from contextguard.retrieval.sparse import ChineseTokenizer


class SnapshotArtifacts:
    """Each immutable snapshot owns its own SQLite branch and Qdrant directory."""

    def __init__(self, workspace: Path, rules: KnowledgeAccessRules, embedding: SearchEmbeddingProvider):
        self.root = workspace / "snapshots"
        self.root.mkdir(parents=True, exist_ok=True)
        self.rules = rules
        self.embedding = embedding
        self._tokenizer = ChineseTokenizer()
        self.repository = self
        self.policy = KnowledgePermissionPolicy(self, rules=rules)
        self._index_locks: dict[str, Lock] = {}
        self._leases: dict[str, tuple[SnapshotResources, int]] = {}
        self._registry_lock = Lock()

    def _directory(self, snapshot_id: str) -> Path:
        return self.root / digest(snapshot_id)

    def _repository(self, snapshot_id: str) -> SQLiteKnowledgeRepository:
        path = self._directory(snapshot_id) / "knowledge.sqlite"
        if not path.is_file():
            raise RecordNotFound("snapshot artifacts are unavailable")
        return SQLiteKnowledgeRepository(path, project_ids=self.rules.projects)

    def get(self, knowledge_id: str, *, snapshot_id: str):
        return self._repository(snapshot_id).get(knowledge_id, snapshot_id=snapshot_id)

    def list_records(self, *, snapshot_id: str):
        return self._repository(snapshot_id).list_records(snapshot_id=snapshot_id)

    def list_chunks(self, knowledge_id: str, *, snapshot_id: str):
        return self._repository(snapshot_id).list_chunks(knowledge_id, snapshot_id=snapshot_id)

    def corpus(self, snapshot_id: str) -> SnapshotCorpus:
        repository = self._repository(snapshot_id)
        return SnapshotCorpus(repository, snapshot_id, chunk_repository=repository)

    def bootstrap(self, snapshot_id: str, records: tuple[KnowledgeRecord, ...]):
        directory = self._directory(snapshot_id)
        # An interrupted bootstrap can be retried from the same verified source.
        directory.mkdir(exist_ok=True)
        repo = SQLiteKnowledgeRepository(directory / "knowledge.sqlite", project_ids=self.rules.projects)
        if repo.latest_snapshot_id() != snapshot_id:
            repo.apply(operation_id="bootstrap", records=records, publish_snapshot_id=snapshot_id)
        if {r.knowledge_id: r for r in repo.list_records(snapshot_id=snapshot_id)} != {
            r.knowledge_id: r for r in records
        }:
            raise BackendError("initial snapshot differs from supplied records")
        return self._build(snapshot_id, "bootstrap")

    def build(self, base: str, records: tuple[KnowledgeRecord, ...]):
        snapshot_id = f"release-{uuid4().hex}"
        directory = self._directory(snapshot_id)
        directory.mkdir()
        source_path = self._repository(base).path
        try:
            with (
                closing(sqlite3.connect(source_path.as_uri() + "?mode=ro", uri=True)) as source,
                closing(sqlite3.connect(directory / "knowledge.sqlite")) as target,
            ):
                source.backup(target)
        except sqlite3.Error:
            raise BackendError("knowledge branch backup failed") from None
        repo = self._repository(snapshot_id)
        repo.apply(
            operation_id=snapshot_id, records=records, expected_snapshot_id=base,
            publish_snapshot_id=snapshot_id,
        )
        return self._build(snapshot_id, base)

    def _open_dense(self, snapshot_id: str, *, building: bool = False):
        path = self._directory(snapshot_id) / "qdrant"
        if not building and not (path / "contextguard-index.json").is_file():
            raise BackendError("published index manifest is unavailable")
        return DenseIndex(path, self.embedding)

    def _index_lock(self, snapshot_id):
        with self._registry_lock:
            return self._index_locks.setdefault(snapshot_id, Lock())

    def _descriptor(self, resources: SnapshotResources, base: str) -> PreparedSnapshot:
        corpus = resources.corpus
        return PreparedSnapshot(
            snapshot_id=corpus.snapshot_id, previous_snapshot_id=base,
            corpus_fingerprint=corpus.content_id,
            dense_index_version=resources.dense.info(corpus.snapshot_id, content_id=corpus.content_id).index_version,
            sparse_index_version=resources.sparse.version(corpus.snapshot_id, content_id=corpus.content_id),
            embedding_fingerprint=self.embedding.fingerprint,
        )

    def _resources(self, corpus, dense):
        sparse = BM25Index(corpus, tokenizer=self._tokenizer)
        return SnapshotResources(corpus, dense, sparse, MetadataAwareRetriever(corpus, dense=dense, sparse=sparse))

    def _build(self, snapshot_id: str, base: str):
        started = perf_counter()
        cache = getattr(self.embedding, "cache_info", None)
        before_cache = cache() if cache else None
        corpus = self.corpus(snapshot_id)
        with self._index_lock(snapshot_id), self._open_dense(snapshot_id, building=True) as dense:
            dense.build(corpus)
            prepared = self._descriptor(self._resources(corpus, dense), base)
        after_cache = cache() if cache else None
        return prepared, {
            "records": len(corpus.records), "chunks": len(corpus.chunks),
            "embedding_cache_hits": after_cache.hits - before_cache.hits if before_cache else None,
            "embedding_cache_misses": after_cache.misses - before_cache.misses if before_cache else None,
            "index_build_ms": (perf_counter() - started) * 1000,
            "index_verified": True,
            "records_fingerprint": self._record_fingerprint(corpus),
        }

    @staticmethod
    def _record_fingerprint(corpus):
        return digest({
            key: {**record.model_dump(mode="json"), "allowed_roles": sorted(record.allowed_roles)}
            for key, record in corpus.records.items()
        })

    @contextmanager
    def _lease(self, snapshot_id):
        lock = self._index_lock(snapshot_id)
        with lock:
            prior = self._leases.get(snapshot_id)
            if prior is None:
                corpus = self.corpus(snapshot_id)
                dense = self._open_dense(snapshot_id)
                try:
                    resource = self._resources(corpus, dense)
                except BaseException:
                    dense.close()
                    raise
                self._leases[snapshot_id] = (resource, 1)
            else:
                resource, readers = prior
                self._leases[snapshot_id] = (resource, readers + 1)
        try:
            yield resource
        finally:
            with lock:
                _, readers = self._leases[snapshot_id]
                if readers == 1:
                    del self._leases[snapshot_id]
                    resource.dense.close()
                else:
                    self._leases[snapshot_id] = (resource, readers - 1)

    @contextmanager
    def open(self, bindings):
        """Reuse the process-local Qdrant client across concurrent snapshot readers."""
        with ExitStack() as stack:
            resources = {}
            for expected, metrics in bindings:
                snapshot_id = expected.snapshot_id
                resource = stack.enter_context(self._lease(snapshot_id))
                if (
                    self._descriptor(resource, expected.previous_snapshot_id) != expected
                    or self._record_fingerprint(resource.corpus) != metrics["records_fingerprint"]
                ):
                    raise BackendError("snapshot and indexes no longer match the validated artifacts")
                resources[snapshot_id] = resource
            yield resources
