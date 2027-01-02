"""Cross-encoder re-ranking for hybrid search results."""
from __future__ import annotations

import re
from functools import lru_cache

from oncall.config import RERANKER_MODEL
from oncall.search.base import Hit


@lru_cache(maxsize=None)
def _load_model(model_name: str):
    from sentence_transformers import CrossEncoder

    return CrossEncoder(model_name)


class CrossEncoderReranker:
    def __init__(self, model_name: str = RERANKER_MODEL) -> None:
        self.model_name = model_name

    def rerank(self, query: str, hits: list[Hit], top_k: int) -> list[Hit]:
        if top_k <= 0 or not hits:
            return []

        pairs = [(query, hit.doc["search_text"]) for hit in hits]
        scores = _load_model(self.model_name).predict(pairs)
        scored = [Hit(hit.id, float(score), hit.doc) for hit, score in zip(hits, scores, strict=True)]
        return sorted(scored, key=lambda hit: hit.score, reverse=True)[:top_k]


class FakeReranker:
    """Offline reranker that scores the number of query words present in each hit."""

    def rerank(self, query: str, hits: list[Hit], top_k: int) -> list[Hit]:
        if top_k <= 0:
            return []

        query_words = re.findall(r"\b\w+\b", query.lower())
        scored = []
        for hit in hits:
            document_words = set(re.findall(r"\b\w+\b", hit.doc["search_text"].lower()))
            score = sum(word in document_words for word in query_words)
            scored.append(Hit(hit.id, float(score), hit.doc))
        return sorted(scored, key=lambda hit: hit.score, reverse=True)[:top_k]
