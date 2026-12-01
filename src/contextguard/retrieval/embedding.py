"""CPU embeddings with explicit provenance and an in-memory LRU cache."""

import os
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from hashlib import sha256
from math import hypot, isfinite
from threading import RLock
from typing import Protocol, Self

from pydantic import NonNegativeInt, PositiveInt

from contextguard.contracts import BackendError, EmbeddingProvider, ModelOrigin
from contextguard.contracts.common import ContractModel, NonBlank


class SearchEmbeddingProvider(EmbeddingProvider, Protocol):
    @property
    def model_name(self) -> str: ...

    @property
    def dimension(self) -> int: ...

    @property
    def fingerprint(self) -> str: ...

    @property
    def origin(self) -> ModelOrigin: ...

    def embed_query(self, query: str) -> Sequence[float]: ...


_DEFAULT_MODEL = "BAAI/bge-small-zh-v1.5"
_DEFAULT_REVISION = "7999e1d3359715c523056ef9478215996d62a620"


class EmbeddingSettings(ContractModel):
    model_name: NonBlank = _DEFAULT_MODEL
    dimension: PositiveInt = 512
    revision: NonBlank | None = None
    batch_size: PositiveInt = 32
    max_sequence_length: PositiveInt = 512
    query_prefix: str = "为这个句子生成表示以用于检索相关文章："
    cache_entries: NonNegativeInt = 2048
    local_files_only: bool = False

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Self:
        source = os.environ if env is None else env
        return cls.model_validate({
            field: source[key]
            for field in cls.model_fields
            if (key := f"CONTEXTGUARD_EMBEDDING_{field.upper()}") in source
        })


class EmbeddingLoadError(BackendError):
    """The configured embedding model could not be initialized."""


@dataclass(frozen=True, slots=True)
class EmbeddingCacheInfo:
    hits: int
    misses: int
    entries: int


def normalize(vector: Sequence[float], dimension: int) -> tuple[float, ...]:
    try:
        values = tuple(float(value) for value in vector)
    except (TypeError, ValueError, OverflowError):
        raise BackendError("Invalid embedding vector") from None
    if len(values) != dimension or not all(map(isfinite, values)):
        raise BackendError("Invalid embedding vector")
    length = hypot(*values)
    if not isfinite(length) or length == 0:
        raise BackendError("Invalid embedding norm")
    return tuple(value / length for value in values)


class BGEEmbeddingProvider:
    origin = ModelOrigin.LIVE

    def __init__(self, settings: EmbeddingSettings | None = None) -> None:
        self._settings = settings if settings is not None else EmbeddingSettings.from_env()
        config = self._settings.model_dump_json(
            exclude={"batch_size", "cache_entries", "local_files_only", "revision"},
        )
        self._fingerprint = sha256(
            f"sentence-transformers-cpu-l2-v1:{self.revision}:{config}".encode(),
        ).hexdigest()
        self._model = None
        self._cache: OrderedDict[str, tuple[float, ...]] = OrderedDict()
        self._hits = self._misses = 0
        self._lock = RLock()

    @property
    def settings(self) -> EmbeddingSettings:
        return self._settings

    @property
    def model_name(self) -> str:
        return self.settings.model_name

    @property
    def dimension(self) -> int:
        return self.settings.dimension

    @property
    def fingerprint(self) -> str:
        return self._fingerprint

    @property
    def revision(self) -> str | None:
        return self.settings.revision or (
            _DEFAULT_REVISION if self.model_name == _DEFAULT_MODEL else None
        )

    def _load_model(self):
        from sentence_transformers import SentenceTransformer

        model = SentenceTransformer(
            self.model_name, device="cpu", revision=self.revision,
            local_files_only=self.settings.local_files_only, trust_remote_code=False,
        )
        if model.get_embedding_dimension() != self.dimension:
            raise ValueError("configured dimension does not match model")
        if self.settings.max_sequence_length > model.max_seq_length:
            raise ValueError("configured sequence length exceeds model limit")
        model.max_seq_length = self.settings.max_sequence_length
        return model

    def cache_info(self) -> EmbeddingCacheInfo:
        with self._lock:
            return EmbeddingCacheInfo(self._hits, self._misses, len(self._cache))

    def embed_query(self, query: str) -> Sequence[float]:
        return self.embed((self.settings.query_prefix + query,))[0]

    def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        if not texts:
            return ()
        with self._lock:
            resolved = {}
            missing = {}
            for text in texts:
                if text in resolved or text in missing:
                    self._hits += 1
                elif text in self._cache:
                    self._hits += 1
                    self._cache.move_to_end(text)
                    resolved[text] = self._cache[text]
                else:
                    self._misses += 1
                    missing[text] = None
            if missing:
                if self._model is None:
                    try:
                        self._model = self._load_model()
                    except Exception as exc:
                        raise EmbeddingLoadError(
                            f"Embedding model load failed ({type(exc).__name__})"
                        ) from None
                try:
                    encoded = self._model.encode(
                        list(missing), batch_size=self.settings.batch_size,
                        normalize_embeddings=True, show_progress_bar=False,
                    )
                    fresh = {
                        text: normalize(vector, self.dimension)
                        for text, vector in zip(missing, encoded, strict=True)
                    }
                except Exception as exc:
                    raise BackendError(f"Embedding encoding failed ({type(exc).__name__})") from None
                resolved.update(fresh)
                for text, vector in fresh.items():
                    self._cache[text] = vector
                    if len(self._cache) > self.settings.cache_entries:
                        self._cache.popitem(last=False)
            return tuple(resolved[text] for text in texts)
