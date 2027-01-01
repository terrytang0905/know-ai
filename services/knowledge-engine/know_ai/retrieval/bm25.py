"""Okapi BM25 retriever with CJK + English + code-identifier tokenization."""

from __future__ import annotations

from collections import Counter
import math
from typing import Callable

from know_ai.models import CompiledChunk
from know_ai.text import tokenize


class BM25Retriever:
    """In-memory Okapi BM25 index supporting incremental upsert and delete."""

    def __init__(self, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self._chunks: dict[str, CompiledChunk] = {}
        self._doc_tf: dict[str, Counter[str]] = {}
        self._doc_len: dict[str, int] = {}
        self._df: Counter[str] = Counter()
        self._total_len: int = 0

    def upsert_chunks(self, chunks: list[CompiledChunk]) -> None:
        for ch in chunks:
            if ch.chunk_id in self._chunks:
                self._remove_chunk(ch.chunk_id)
            tokens = self._chunk_tokens(ch)
            tf = Counter(tokens)
            self._chunks[ch.chunk_id] = ch
            self._doc_tf[ch.chunk_id] = tf
            length = sum(tf.values())
            self._doc_len[ch.chunk_id] = length
            self._total_len += length
            for term in tf:
                self._df[term] += 1

    def delete_document(self, doc_id: str, tenant_id: str | None = None) -> None:
        to_remove = [
            cid
            for cid, ch in self._chunks.items()
            if ch.doc_id == doc_id and (tenant_id is None or ch.tenant_id == tenant_id)
        ]
        for cid in to_remove:
            self._remove_chunk(cid)

    def _remove_chunk(self, chunk_id: str) -> None:
        self._chunks.pop(chunk_id, None)
        tf = self._doc_tf.pop(chunk_id, None)
        length = self._doc_len.pop(chunk_id, 0)
        self._total_len -= length
        if tf:
            for term in tf:
                self._df[term] -= 1
                if self._df[term] <= 0:
                    del self._df[term]

    @staticmethod
    def _chunk_tokens(ch: CompiledChunk) -> list[str]:
        # Field weighting: section_path, doc_id, and entities repeated for stronger title/header signal
        body = tokenize(ch.text)
        section = tokenize(ch.section_path)
        meta_terms = tokenize(f"{ch.doc_id} {ch.doc_family} {' '.join(ch.entities)}")
        return body + section * 2 + meta_terms

    def snapshot_for_query(self) -> "BM25Retriever":
        """Create a fast shallow read-only snapshot so queries can execute lock-free outside engine._lock."""
        snap = BM25Retriever(k1=self.k1, b=self.b)
        snap._chunks = dict(self._chunks)
        snap._doc_tf = dict(self._doc_tf)
        snap._doc_len = dict(self._doc_len)
        snap._df = Counter(self._df)
        snap._total_len = self._total_len
        return snap

    def term_idf(self, term: str) -> float:
        n = max(1, len(self._chunks))
        df = self._df.get(term, 0)
        return math.log(1.0 + (n - df + 0.5) / (df + 0.5))

    def search(
        self,
        query: str,
        *,
        top_k: int = 10,
        predicate: Callable[[CompiledChunk], bool] | None = None,
    ) -> list[tuple[CompiledChunk, float]]:
        q_tokens = tokenize(query)
        if not q_tokens or not self._chunks:
            return []

        n = len(self._chunks)
        avgdl = max(1.0, self._total_len / n)
        q_counts = Counter(q_tokens)

        scored: list[tuple[CompiledChunk, float]] = []
        for cid, ch in self._chunks.items():
            if predicate is not None and not predicate(ch):
                continue
            tf_map = self._doc_tf[cid]
            dl = self._doc_len[cid]
            if dl == 0:
                continue
            score = 0.0
            for term, q_freq in q_counts.items():
                tf = tf_map.get(term, 0)
                if tf == 0:
                    continue
                idf = self.term_idf(term)
                denom = tf + self.k1 * (1.0 - self.b + self.b * (dl / avgdl))
                score += idf * ((tf * (self.k1 + 1.0)) / denom) * (1.0 + 0.15 * (q_freq - 1))
            if score > 0.0:
                scored.append((ch, score))

        scored.sort(key=lambda item: (-item[1], item[0].chunk_id))
        return scored[:top_k]
