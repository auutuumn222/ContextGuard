"""Retrieval scores and deterministic rank-based fusion."""

from collections.abc import Sequence
from dataclasses import dataclass

from contextguard.contracts import BackendError


@dataclass(frozen=True, slots=True)
class SearchHit:
    chunk_id: str
    knowledge_id: str
    score: float


@dataclass(frozen=True, slots=True)
class RankedHit:
    chunk_id: str
    knowledge_id: str
    dense_rank: int | None = None
    sparse_rank: int | None = None
    dense_score: float | None = None
    sparse_score: float | None = None
    fusion_score: float | None = None

    @property
    def score(self) -> float:
        if self.fusion_score is not None:
            return self.fusion_score
        if self.dense_score is not None:
            return self.dense_score
        if self.sparse_score is not None:
            return self.sparse_score
        raise BackendError("Missing score for ranked hit")


@dataclass(frozen=True, slots=True)
class RRFConfig:
    k: int = 60
    dense_candidates: int = 30
    sparse_candidates: int = 30

    def __post_init__(self) -> None:
        if self.k < 0 or min(self.dense_candidates, self.sparse_candidates) < 1:
            raise ValueError("RRF requires k >= 0 and positive candidate depths")


def reciprocal_rank_fusion(
    dense: Sequence[SearchHit], sparse: Sequence[SearchHit], *, k: int = 60, top_k: int,
) -> tuple[RankedHit, ...]:
    if k < 0 or top_k < 0:
        raise ValueError("k and top_k must be nonnegative")

    def ranks(hits: Sequence[SearchHit]) -> dict[str, tuple[int, SearchHit]]:
        result = {}
        for hit in hits:
            previous = result.setdefault(hit.chunk_id, (len(result) + 1, hit))[1]
            if previous.knowledge_id != hit.knowledge_id:
                raise BackendError("Conflicting knowledge IDs for one chunk")
        return result

    dense_ranks, sparse_ranks = ranks(dense), ranks(sparse)
    fused = []
    for chunk_id in dense_ranks.keys() | sparse_ranks.keys():
        dense_rank, dense_hit = dense_ranks.get(chunk_id, (None, None))
        sparse_rank, sparse_hit = sparse_ranks.get(chunk_id, (None, None))
        if dense_hit and sparse_hit and dense_hit.knowledge_id != sparse_hit.knowledge_id:
            raise BackendError("Conflicting knowledge IDs across indexes")
        fused.append(RankedHit(
            chunk_id=chunk_id,
            knowledge_id=(dense_hit or sparse_hit).knowledge_id,
            dense_rank=dense_rank, sparse_rank=sparse_rank,
            dense_score=dense_hit.score if dense_hit else None,
            sparse_score=sparse_hit.score if sparse_hit else None,
            fusion_score=sum(1 / (k + rank) for rank in (dense_rank, sparse_rank) if rank is not None),
        ))
    fused.sort(key=lambda hit: (-hit.score, hit.chunk_id))
    return tuple(fused[:top_k])
