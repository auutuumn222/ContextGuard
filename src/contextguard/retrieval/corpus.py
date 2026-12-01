"""Deterministic chunking and content identity shared by both indexes."""

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from hashlib import sha256
from types import MappingProxyType

from contextguard.contracts import (
    BackendError, KnowledgeRecord, KnowledgeRepository, KnowledgeStatus, SnapshotIndexRepository,
)


def digest(value: object) -> str:
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Chunk:
    chunk_id: str
    knowledge_id: str
    text: str

    def __post_init__(self) -> None:
        if not all(value.strip() for value in (self.chunk_id, self.knowledge_id, self.text)):
            raise ValueError("chunk ID, knowledge ID and text are required")

    @property
    def identity(self) -> tuple[str, str]:
        return self.knowledge_id, digest(self.text)

    @property
    def evidence_id(self) -> str:
        return "ev-" + digest(self.chunk_id)


def chunk_map(chunks: Iterable[Chunk]) -> dict[str, Chunk]:
    result = {}
    for chunk in chunks:
        if chunk.chunk_id in result:
            raise ValueError("duplicate chunk ID")
        result[chunk.chunk_id] = chunk
    return dict(sorted(result.items()))


@dataclass(frozen=True, slots=True)
class ChunkingConfig:
    max_chars: int = 200
    overlap_chars: int = 32

    def __post_init__(self) -> None:
        if not 0 <= self.overlap_chars < self.max_chars:
            raise ValueError("require 0 <= overlap_chars < max_chars")

    def split(self, record: KnowledgeRecord) -> Iterable[Chunk]:
        content = record.content
        start = 0
        while start < len(content):
            end = start + self.max_chars
            text = content[start:end].strip()
            if text:
                yield Chunk(digest((record.knowledge_id, start)), record.knowledge_id, text)
            if end >= len(content):
                break
            start = end - self.overlap_chars


class SnapshotCorpus:
    """Trusted serving corpus built from one immutable repository snapshot."""

    def __init__(
        self, repository: KnowledgeRepository, snapshot_id: str,
        *, chunking: ChunkingConfig = ChunkingConfig(),
        chunk_repository: SnapshotIndexRepository | None = None,
    ) -> None:
        if not snapshot_id.strip():
            raise ValueError("snapshot ID is required")
        records = {}
        for record in repository.list_records(snapshot_id=snapshot_id):
            if record.knowledge_id in records:
                raise BackendError("Repository returned duplicate knowledge versions")
            records[record.knowledge_id] = record
        if chunk_repository is not None and chunk_repository is not repository:
            raise ValueError("records and chunks must come from the same repository")
        searchable = [key for key, record in records.items() if record.status != KnowledgeStatus.REVOKED]
        if chunk_repository is None:
            chunks = chunk_map(chunk for key in searchable for chunk in chunking.split(records[key]))
        else:
            canonical = []
            for key in searchable:
                parts = chunk_repository.list_chunks(key, snapshot_id=snapshot_id)
                if not parts or any(part.knowledge_id != key for part in parts):
                    raise BackendError("Repository returned invalid canonical chunks")
                canonical.extend(Chunk(part.chunk_id, key, part.content) for part in parts)
            chunks = chunk_map(canonical)
        self._snapshot_id = snapshot_id
        self._records = MappingProxyType(records)
        self._chunks = MappingProxyType(chunks)
        self._content_id = digest({key: chunk.identity for key, chunk in chunks.items()})

    @property
    def snapshot_id(self) -> str:
        return self._snapshot_id

    @property
    def records(self) -> Mapping[str, KnowledgeRecord]:
        return self._records

    @property
    def chunks(self) -> Mapping[str, Chunk]:
        return self._chunks

    @property
    def content_id(self) -> str:
        return self._content_id
