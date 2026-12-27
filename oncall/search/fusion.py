"""Reciprocal Rank Fusion (Cormack et al., 2009).

score(doc) = sum over rankings of 1 / (k + rank), rank starting at 1.

Done client-side on purpose: it's ~10 lines, works with any backend, and you can explain
every number in an interview. (Elasticsearch also has a built-in `rrf` retriever; check your
version's license tier before relying on it.)
"""
from __future__ import annotations

from oncall.config import RRF_K


def rrf(rankings: list[list[str]], k: int = RRF_K, weights: list[float] | None = None) -> list[tuple[str, float]]:
    weights = weights or [1.0] * len(rankings)
    scores: dict[str, float] = {}
    for ranking, w in zip(rankings, weights):
        for rank, doc_id in enumerate(ranking, start=1):
            scores[doc_id] = scores.get(doc_id, 0.0) + w / (k + rank)
    return sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
