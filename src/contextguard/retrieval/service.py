"""Contract-compatible retrieval and in-process ranking diagnostics."""

from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum
from time import perf_counter

from contextguard.contracts import (
    AuthorizedRetrievalRequest, BackendError, Evidence, EvidenceEligibility, ExcludedSummary,
    ModelOrigin, RetrievalMetadata, RetrievalResult,
)

from .corpus import Chunk, SnapshotCorpus, digest
from .dense import DenseIndex
from .policy import classify, granted_records
from .ranking import RRFConfig, RankedHit, reciprocal_rank_fusion
from .sparse import BM25Index


class Strategy(StrEnum):
    DENSE = "dense"
    SPARSE = "sparse"
    HYBRID = "hybrid"


_RULE_PRIORITY = {
    EvidenceEligibility.CURRENT_RULE: 0,
    EvidenceEligibility.HISTORICAL_RULE: 0,
    EvidenceEligibility.HISTORICAL_BACKGROUND: 1,
    EvidenceEligibility.PENDING_BACKGROUND: 1,
}


@dataclass(frozen=True, slots=True)
class CandidateRank:
    evidence_id: str
    ranking: RankedHit
    eligibility: EvidenceEligibility | None = None
    result_rank: int | None = None


@dataclass(frozen=True, slots=True)
class RetrievalRun:
    # The raw query is available to the caller in memory. Keep it out of operational traces.
    query: str = field(repr=False)
    snapshot_id: str
    strategy: str
    index_version: str | None
    duration_ms: float
    candidates: tuple[CandidateRank, ...] = ()
    excluded_summary: ExcludedSummary = ExcludedSummary()
    embedding_origin: ModelOrigin | None = None
    dense_index_version: str | None = None
    sparse_index_version: str | None = None
    rrf_config: RRFConfig | None = None


def checked_chunk(
    corpus: SnapshotCorpus, ranking: RankedHit, candidate_ids: frozenset[str],
) -> Chunk:
    chunk = corpus.chunks.get(ranking.chunk_id)
    if chunk is None or chunk.knowledge_id != ranking.knowledge_id or chunk.knowledge_id not in candidate_ids:
        raise BackendError("Retriever returned an out-of-scope chunk")
    return chunk


class MetadataAwareRetriever:
    def __init__(
        self, corpus: SnapshotCorpus, *, dense: DenseIndex | None = None,
        sparse: BM25Index | None = None, strategy: Strategy = Strategy.HYBRID,
        rrf: RRFConfig = RRFConfig(),
    ) -> None:
        self._corpus = corpus
        self._strategy = Strategy(strategy)
        if self._strategy != Strategy.SPARSE and dense is None:
            raise ValueError("Dense index required for strategy")
        if self._strategy != Strategy.DENSE and sparse is None:
            raise ValueError("Sparse index required for strategy")
        self._dense = dense if self._strategy != Strategy.SPARSE else None
        self._sparse = sparse if self._strategy != Strategy.DENSE else None
        self._rrf = rrf

    @property
    def snapshot_id(self) -> str:
        return self._corpus.snapshot_id

    @property
    def strategy(self) -> Strategy:
        return self._strategy

    @property
    def embedding_origin(self) -> ModelOrigin | None:
        return self._dense.embedding_origin if self._dense is not None else None

    def _rank(
        self, query: str, top_k: int, candidate_ids: frozenset[str],
    ) -> tuple[tuple[RankedHit, ...], str | None, str | None]:
        dense_hits = sparse_hits = ()
        dense_version = sparse_version = None
        if query and candidate_ids and top_k > 0:
            scope = {
                "snapshot_id": self.snapshot_id, "candidate_ids": candidate_ids,
                "content_id": self._corpus.content_id,
            }
            if self._dense is not None:
                depth = top_k if self._strategy == Strategy.DENSE else self._rrf.dense_candidates
                dense_info, dense_hits = self._dense.search(query, top_k=depth, **scope)
                dense_version = dense_info.index_version
            if self._sparse is not None:
                depth = top_k if self._strategy == Strategy.SPARSE else self._rrf.sparse_candidates
                sparse_hits = self._sparse.search(query, top_k=depth, **scope)
                sparse_version = self._sparse.version(self.snapshot_id, content_id=self._corpus.content_id)

        if self._strategy == Strategy.HYBRID:
            ranked = reciprocal_rank_fusion(
                dense_hits, sparse_hits, k=self._rrf.k, top_k=len(dense_hits) + len(sparse_hits),
            )
        elif self._strategy == Strategy.DENSE:
            ranked = tuple(
                RankedHit(hit.chunk_id, hit.knowledge_id, dense_rank=rank, dense_score=hit.score)
                for rank, hit in enumerate(dense_hits, 1)
            )
        else:
            ranked = tuple(
                RankedHit(hit.chunk_id, hit.knowledge_id, sparse_rank=rank, sparse_score=hit.score)
                for rank, hit in enumerate(sparse_hits, 1)
            )

        for hit in ranked:
            checked_chunk(self._corpus, hit, candidate_ids)
        return ranked, dense_version, sparse_version

    def retrieve(self, request: AuthorizedRetrievalRequest) -> RetrievalResult:
        return self.retrieve_with_run(request)[0]

    def retrieve_with_run(
        self, request: AuthorizedRetrievalRequest,
    ) -> tuple[RetrievalResult, RetrievalRun]:
        started = perf_counter()
        records = granted_records(self._corpus, request)
        eligible = {}
        excluded = Counter()
        for key, record in records.items():
            eligibility, exclusion = classify(
                record, as_of=request.as_of, include_history=request.include_history,
                include_pending=request.include_pending,
            )
            if eligibility is None:
                excluded[exclusion] += 1
            else:
                eligible[key] = eligibility

        ranked = []
        dense_version = sparse_version = None
        for priority in (0, 1):
            candidate_ids = frozenset(
                key for key, eligibility in eligible.items() if _RULE_PRIORITY[eligibility] == priority
            )
            hits, dense_id, sparse_id = self._rank(request.query.strip(), request.top_k, candidate_ids)
            ranked.extend(hits)
            if dense_version and dense_id and dense_version != dense_id:
                raise BackendError("Dense index changed during retrieval")
            dense_version = dense_id or dense_version
            sparse_version = sparse_id or sparse_version
        index_version = (
            digest((dense_version, sparse_version))
            if dense_version and sparse_version else dense_version or sparse_version
        )
        ordered = sorted(ranked, key=lambda hit: (
            _RULE_PRIORITY[eligible[hit.knowledge_id]], -hit.score,
            -records[hit.knowledge_id].authority_level, hit.chunk_id,
        ))
        evidence = []
        diagnostics = []
        for rank, hit in enumerate(ordered, 1):
            chunk = self._corpus.chunks[hit.chunk_id]
            eligibility = eligible[hit.knowledge_id]
            diagnostics.append(CandidateRank(
                chunk.evidence_id, hit, eligibility, rank if rank <= request.top_k else None,
            ))
            if rank <= request.top_k:
                record = records[hit.knowledge_id]
                evidence.append(Evidence(
                    evidence_id=chunk.evidence_id, knowledge_id=chunk.knowledge_id,
                    chunk_id=chunk.chunk_id, content=chunk.text, project_id=record.project_id,
                    version=record.version, status=record.status, source_uri=record.source_uri,
                    retrieval_score=hit.score, eligibility=eligibility,
                ))

        duration = (perf_counter() - started) * 1000
        summary = ExcludedSummary(**excluded)
        result = RetrievalResult(
            request_id=request.request_id, evidence=tuple(evidence), excluded_summary=summary,
            retrieval_metadata=RetrievalMetadata(
                knowledge_snapshot_id=self.snapshot_id, strategy=self._strategy,
                duration_ms=round(duration),
            ),
        )
        return result, RetrievalRun(
            query=request.query, snapshot_id=self.snapshot_id, strategy=self._strategy,
            index_version=index_version, duration_ms=duration, candidates=tuple(diagnostics),
            excluded_summary=summary, embedding_origin=self.embedding_origin,
            dense_index_version=dense_version, sparse_index_version=sparse_version,
            rrf_config=self._rrf if self._strategy == Strategy.HYBRID else None,
        )
