"""Deterministic Chinese tokenization and candidate-scoped BM25."""

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from math import isfinite, log1p
from tempfile import TemporaryDirectory
from threading import RLock

from contextguard.contracts import BackendError

from .corpus import SnapshotCorpus, digest
from .ranking import SearchHit

_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U000323af]+")


class ChineseTokenizer:
    def __init__(self) -> None:
        try:
            import jieba
        except ImportError:
            raise BackendError("BM25 requires the retrieval extra (jieba)") from None
        self._tokenizer = jieba.Tokenizer()
        # Build the dictionary in process-local memory without reusing a shared pickle.
        with TemporaryDirectory(prefix="contextguard-jieba-") as temporary:
            self._tokenizer.tmp_dir = temporary
            self._tokenizer.initialize()
        self.version = f"jieba-{jieba.__version__}-han-bigrams-v1"
        self._lock = RLock()

    def tokenize(self, text: str) -> tuple[str, ...]:
        normalized = unicodedata.normalize("NFKC", text).casefold()
        with self._lock:
            words = [
                word for segment in self._tokenizer.cut(normalized, HMM=False)
                for word in _WORD.findall(segment)
            ]
        for run in _HAN.findall(normalized):
            words.extend(f"han:{run[i:i+2]}" for i in range(len(run) - 1))
        return tuple(words)


class BM25Index:
    def __init__(
        self, corpus: SnapshotCorpus, *, k1: float = 1.5, b: float = 0.75,
        tokenizer: ChineseTokenizer | None = None,
    ) -> None:
        if not isfinite(k1) or k1 <= 0 or not 0 <= b <= 1:
            raise ValueError("BM25 requires k1 > 0 and 0 <= b <= 1")
        self._k1, self._b = k1, b
        self._tokenizer = tokenizer if tokenizer is not None else ChineseTokenizer()
        self._snapshot_id = corpus.snapshot_id
        self._content_id = corpus.content_id
        self._index_version = digest((
            "bm25-v1", self._snapshot_id, self._content_id, self._tokenizer.version, k1, b,
        ))
        self._documents = {
            key: Counter(self._tokenizer.tokenize(chunk.text))
            for key, chunk in corpus.chunks.items()
        }
        self._lengths = {key: frequencies.total() for key, frequencies in self._documents.items()}
        self._knowledge_chunks = {}
        for key, chunk in corpus.chunks.items():
            self._knowledge_chunks.setdefault(chunk.knowledge_id, []).append(key)

    def version(self, snapshot_id: str, *, content_id: str | None = None) -> str:
        if snapshot_id != self._snapshot_id or (
            content_id is not None and content_id != self._content_id
        ):
            raise BackendError("BM25 index snapshot or corpus mismatch")
        return self._index_version

    def search(
        self, query: str, *, snapshot_id: str, candidate_ids: frozenset[str], top_k: int,
        content_id: str | None = None,
    ) -> tuple[SearchHit, ...]:
        if top_k < 0:
            raise ValueError("top_k must be nonnegative")
        self.version(snapshot_id, content_id=content_id)
        if not query.strip() or not candidate_ids or top_k == 0:
            return ()
        scope = sorted(
            (chunk_id, knowledge_id)
            for knowledge_id in candidate_ids
            for chunk_id in self._knowledge_chunks.get(knowledge_id, ())
        )
        if not scope:
            return ()
        terms = sorted(set(self._tokenizer.tokenize(query)))
        if not terms:
            return ()
        avg_length = sum(self._lengths[key] for key, _ in scope) / len(scope)
        if not avg_length:
            return ()

        def idf_scores() -> Iterable[tuple[str, float]]:
            for term in terms:
                frequency = sum(term in self._documents[key] for key, _ in scope)
                if frequency:
                    yield term, log1p((len(scope) - frequency + 0.5) / (frequency + 0.5))

        weights = tuple(idf_scores())
        hits = []
        for key, knowledge_id in scope:
            normalization = self._k1 * (1 - self._b + self._b * self._lengths[key] / avg_length)
            score = 0.0
            for term, idf in weights:
                frequency = self._documents[key].get(term, 0)
                if frequency:
                    score += idf * frequency * (self._k1 + 1) / (frequency + normalization)
            if score > 0:
                hits.append(SearchHit(key, knowledge_id, score))
        hits.sort(key=lambda hit: (-hit.score, hit.chunk_id))
        return tuple(hits[:top_k])
