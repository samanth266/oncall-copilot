"""The search interface the MCP tools (week 2) will call. Two implementations:
LocalBackend (in-memory, for tests) and ESBackend (Elasticsearch, the real thing)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from oncall.search.fusion import rrf


@dataclass
class Filters:
    services: list[str] | None = None
    levels: list[str] | None = None
    start: str | None = None          # ISO timestamp, inclusive (logs only)
    end: str | None = None
    exclude_status: list[str] = field(default_factory=list)  # e.g. ["deprecated"] for runbooks


@dataclass
class Hit:
    id: str
    score: float
    doc: dict


class SearchBackend(Protocol):
    def keyword(self, index: str, query: str, k: int = 10, filters: Filters | None = None) -> list[Hit]: ...
    def vector(self, index: str, query: str, k: int = 10, filters: Filters | None = None) -> list[Hit]: ...
    def list_logs(self, filters: Filters | None = None, k: int = 20) -> list[Hit]: ...


class Reranker(Protocol):
    def rerank(self, query: str, hits: list[Hit], top_k: int) -> list[Hit]: ...


def hybrid(backend: SearchBackend, index: str, query: str, k: int = 10,
           filters: Filters | None = None, candidates: int = 50) -> list[Hit]:
    """Keyword + vector, fused with RRF. Pulls `candidates` from each side, returns top k."""
    kw = backend.keyword(index, query, candidates, filters)
    vec = backend.vector(index, query, candidates, filters)
    docs = {h.id: h.doc for h in kw + vec}
    fused = rrf([[h.id for h in kw], [h.id for h in vec]])
    return [Hit(i, s, docs[i]) for i, s in fused[:k]]


def hybrid_rerank(backend: SearchBackend, reranker: Reranker, index: str, query: str, k: int = 10,
                  filters: Filters | None = None, pool: int = 30) -> list[Hit]:
    """Re-rank a larger hybrid result pool, then return only the requested top hits."""
    hits = hybrid(backend, index, query, k=pool, filters=filters)
    return reranker.rerank(query, hits, top_k=k)
