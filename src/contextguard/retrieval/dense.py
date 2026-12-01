"""Snapshot-bound cosine search in Qdrant local mode."""

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from threading import RLock
from typing import Self
from uuid import NAMESPACE_URL, uuid5

from contextguard.contracts import BackendError, ModelOrigin

from .corpus import Chunk, SnapshotCorpus, chunk_map, digest
from .embedding import SearchEmbeddingProvider, normalize
from .ranking import SearchHit

_COLLECTION = "chunks"
_SCHEMA = 1


@dataclass(frozen=True, slots=True)
class DenseIndexInfo:
    snapshot_id: str
    content_id: str
    index_version: str
    model_name: str
    embedding_origin: ModelOrigin


class DenseIndex:
    """Each directory has one owner. Interrupted writes require a rebuild."""

    def __init__(self, path: str | Path, provider: SearchEmbeddingProvider) -> None:
        self._provider = provider
        self._manifest = Path(path) / "contextguard-index.json"
        self._lock = RLock()
        self._closed = False
        try:
            from qdrant_client import QdrantClient, models

            self._models = models
            self._client = QdrantClient(path=str(path), force_disable_check_same_thread=True)
        except Exception as exc:
            raise BackendError(f"Qdrant local index open failed ({type(exc).__name__})") from None

    @property
    def embedding_origin(self) -> ModelOrigin:
        return self._provider.origin

    @property
    def _embedding_config(self) -> tuple[str, str, int, str]:
        return (
            self._provider.model_name, self._provider.fingerprint,
            self._provider.dimension, self._provider.origin.value,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._client.close()
                self._closed = True

    def _write_manifest(self, payload: dict) -> None:
        temporary = self._manifest.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        temporary.replace(self._manifest)

    def _commit(self, snapshot_id: str, entries: dict) -> None:
        self._write_manifest({
            "schema": _SCHEMA, "snapshot_id": snapshot_id, "embedding": self._embedding_config,
            "entries": entries,
        })

    def _read_manifest(self, snapshot_id: str, content_id: str | None) -> tuple[dict, DenseIndexInfo]:
        if self._closed:
            raise BackendError("Dense index is closed")
        try:
            payload = json.loads(self._manifest.read_text(encoding="utf-8"))
            if (
                payload["schema"] != _SCHEMA or payload["snapshot_id"] != snapshot_id
                or payload["embedding"] != list(self._embedding_config)
            ):
                raise BackendError("Dense index snapshot or embedding configuration mismatch")
            entries = payload["entries"]
            actual_content_id = digest(entries)
            if content_id is not None and actual_content_id != content_id:
                raise BackendError("Dense index corpus mismatch")
            count = self._client.count(collection_name=_COLLECTION, exact=True).count
            if count != len(entries):
                raise BackendError("Dense index point count mismatch")
            return entries, DenseIndexInfo(
                snapshot_id, actual_content_id, digest(payload),
                self._provider.model_name, self.embedding_origin,
            )
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError(f"Dense index unavailable ({type(exc).__name__})") from None

    def info(self, snapshot_id: str, *, content_id: str | None = None) -> DenseIndexInfo:
        with self._lock:
            return self._read_manifest(snapshot_id, content_id)[1]

    @staticmethod
    def _point_id(chunk_id: str) -> str:
        return str(uuid5(NAMESPACE_URL, "contextguard/chunk/" + chunk_id))

    def _points(self, chunks: Sequence[Chunk]) -> Iterable:
        for start in range(0, len(chunks), 128):
            batch = chunks[start:start + 128]
            vectors = self._provider.embed([chunk.text for chunk in batch])
            if len(vectors) != len(batch):
                raise BackendError("Wrong number of document embeddings")
            yield [
                self._models.PointStruct(
                    id=self._point_id(chunk.chunk_id),
                    vector=list(normalize(vector, self._provider.dimension)),
                    payload={
                        "chunk_id": chunk.chunk_id, "knowledge_id": chunk.knowledge_id,
                        "content_hash": chunk.identity[1],
                    },
                )
                for chunk, vector in zip(batch, vectors, strict=True)
            ]

    def build(self, corpus: SnapshotCorpus) -> DenseIndexInfo:
        """Replace the collection with chunks from the given trusted snapshot."""
        with self._lock:
            if self._closed:
                raise BackendError("Dense index is closed")
            try:
                self._write_manifest({"building": True})
                if self._client.collection_exists(_COLLECTION):
                    self._client.delete_collection(_COLLECTION)
                self._client.create_collection(
                    collection_name=_COLLECTION,
                    vectors_config=self._models.VectorParams(
                        size=self._provider.dimension, distance=self._models.Distance.COSINE,
                    ),
                )
                for points in self._points(tuple(corpus.chunks.values())):
                    self._client.upsert(collection_name=_COLLECTION, points=points, wait=True)
                self._commit(corpus.snapshot_id, {
                    chunk_id: chunk.identity for chunk_id, chunk in corpus.chunks.items()
                })
                return self.info(corpus.snapshot_id, content_id=corpus.content_id)
            except BackendError:
                raise
            except Exception as exc:
                raise BackendError(f"Dense index build failed ({type(exc).__name__})") from None

    def update(self, corpus: SnapshotCorpus, *, previous_snapshot_id: str) -> DenseIndexInfo:
        """Synchronize the index to the trusted corpus for a new snapshot."""
        with self._lock:
            previous, _ = self._read_manifest(previous_snapshot_id, None)
            changed = tuple(
                chunk for key, chunk in corpus.chunks.items()
                if list(chunk.identity) != previous.get(key)
            )
            return self.apply_changes(
                snapshot_id=corpus.snapshot_id, previous_snapshot_id=previous_snapshot_id,
                upserts=changed, delete_chunk_ids=previous.keys() - corpus.chunks.keys(),
            )

    def apply_changes(
        self, *, snapshot_id: str, previous_snapshot_id: str,
        upserts: Iterable[Chunk] = (), delete_chunk_ids: Iterable[str] = (),
    ) -> DenseIndexInfo:
        """Publish explicit chunk upserts and deletions under a new snapshot ID."""
        if not snapshot_id.strip() or previous_snapshot_id == snapshot_id:
            raise ValueError("Dense updates require a new nonblank snapshot ID")
        changed = chunk_map(upserts)
        removed = sorted(set(delete_chunk_ids))
        if changed.keys() & set(removed):
            raise ValueError("Cannot upsert and delete the same chunk")
        with self._lock:
            try:
                entries, _ = self._read_manifest(previous_snapshot_id, None)
                for key in removed:
                    entries.pop(key, None)
                entries.update({key: chunk.identity for key, chunk in changed.items()})
                self._write_manifest({"building": True})
                for points in self._points(tuple(changed.values())):
                    self._client.upsert(collection_name=_COLLECTION, points=points, wait=True)
                for start in range(0, len(removed), 128):
                    self._client.delete(
                        collection_name=_COLLECTION, wait=True,
                        points_selector=self._models.PointIdsList(
                            points=[self._point_id(key) for key in removed[start:start + 128]],
                        ),
                    )
                self._commit(snapshot_id, entries)
                return self.info(snapshot_id)
            except BackendError:
                raise
            except Exception as exc:
                raise BackendError(f"Dense index update failed ({type(exc).__name__})") from None

    def search(
        self, query: str, *, snapshot_id: str, candidate_ids: frozenset[str],
        top_k: int, content_id: str | None = None,
    ) -> tuple[DenseIndexInfo, tuple[SearchHit, ...]]:
        if top_k < 0:
            raise ValueError("top_k must be nonnegative")
        with self._lock:
            entries, info = self._read_manifest(snapshot_id, content_id)
            if not query.strip() or not candidate_ids or top_k == 0:
                return info, ()
            try:
                vector = normalize(self._provider.embed_query(query), self._provider.dimension)
                scope = self._models.Filter(must=[self._models.FieldCondition(
                    key="knowledge_id", match=self._models.MatchAny(any=sorted(candidate_ids)),
                )])
                limit = top_k + 1
                while True:
                    points = self._client.query_points(
                        collection_name=_COLLECTION, query=list(vector), query_filter=scope,
                        limit=limit, with_payload=True, with_vectors=False,
                    ).points
                    if len(points) < limit or points[top_k - 1].score != points[-1].score:
                        break
                    limit *= 2
                hits = []
                for point in points:
                    payload = point.payload or {}
                    chunk_id = payload.get("chunk_id")
                    knowledge_id = payload.get("knowledge_id")
                    expected = [knowledge_id, payload.get("content_hash")]
                    if (
                        not isinstance(chunk_id, str) or knowledge_id not in candidate_ids
                        or entries.get(chunk_id) != expected or point.id != self._point_id(chunk_id)
                    ):
                        raise BackendError("Dense index returned an inconsistent point")
                    if not isfinite(point.score):
                        raise BackendError("Dense index returned an invalid similarity")
                    cosine = max(-1.0, min(1.0, point.score))
                    hits.append(SearchHit(chunk_id, knowledge_id, cosine))
                hits.sort(key=lambda hit: (-hit.score, hit.chunk_id))
                return info, tuple(hits[:top_k])
            except BackendError:
                raise
            except Exception as exc:
                raise BackendError(f"Dense search failed ({type(exc).__name__})") from None
