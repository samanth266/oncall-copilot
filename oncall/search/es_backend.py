"""Elasticsearch backend: index setup, bulk loading, BM25 and kNN queries.

Hybrid fusion happens client-side in `oncall.search.base.hybrid` (RRF), so this class only
needs the two primitive queries.
"""
from __future__ import annotations

from elasticsearch import Elasticsearch, helpers

from oncall.config import EMBED_DIMS, ES_URL, INCIDENTS_INDEX, LOGS_INDEX, RUNBOOKS_INDEX
from oncall.corpus import EMBEDDED, SERVICE_FIELD
from oncall.search.base import Filters, Hit

_VECTOR = {"type": "dense_vector", "dims": EMBED_DIMS, "index": True, "similarity": "cosine"}
_KW = {"type": "keyword"}
_TEXT = {"type": "text"}

MAPPINGS = {
    RUNBOOKS_INDEX: {"properties": {
        "id": _KW, "runbook_id": _KW, "title": _TEXT, "section": _KW, "text": _TEXT, "search_text": _TEXT,
        "services": _KW, "tags": _KW, "last_reviewed": {"type": "date"}, "status": _KW, "embedding": _VECTOR}},
    INCIDENTS_INDEX: {"properties": {
        "id": _KW, "title": _TEXT, "service": _KW, "alert_at": {"type": "date"}, "resolved_at": {"type": "date"},
        "severity": _KW, "status": _KW, "runbook_id": _KW, "cause_service": _KW, "root_cause": _TEXT,
        "resolution": _TEXT, "search_text": _TEXT, "embedding": _VECTOR}},
    LOGS_INDEX: {"properties": {
        "id": _KW, "@timestamp": {"type": "date"}, "service": _KW, "host": _KW, "level": _KW,
        "message": _TEXT, "search_text": _TEXT, "trace_id": _KW}},
}


class ESBackend:
    def __init__(self, embedder, url: str = ES_URL):
        self.es = Elasticsearch(url, request_timeout=60)
        self.embedder = embedder

    # ---------- setup ----------
    def recreate_indices(self):
        for index, mapping in MAPPINGS.items():
            self.es.options(ignore_status=404).indices.delete(index=index)
            self.es.indices.create(index=index, mappings=mapping,
                                   settings={"number_of_shards": 1, "number_of_replicas": 0})

    def load(self, corpora: dict[str, list[dict]], batch: int = 2000):
        for index, docs in corpora.items():
            if index in EMBEDDED:
                vecs = self.embedder.encode([d["search_text"] for d in docs])
                docs = [{**d, "embedding": v.tolist()} for d, v in zip(docs, vecs)]
            actions = ({"_index": index, "_id": d["id"], "_source": d} for d in docs)
            ok, _ = helpers.bulk(self.es, actions, chunk_size=batch, refresh=False)
            print(f"{index}: {ok} docs")
        self.es.indices.refresh(index=",".join(corpora))

    # ---------- queries ----------
    def _filter_clauses(self, index: str, f: Filters | None) -> tuple[list, list]:
        must, must_not = [], []
        if f is None:
            return must, must_not
        if f.services:
            must.append({"terms": {SERVICE_FIELD[index]: f.services}})
        if f.levels:
            must.append({"terms": {"level": f.levels}})
        if f.start or f.end:
            rng = {k: v for k, v in (("gte", f.start), ("lte", f.end)) if v}
            must.append({"range": {"@timestamp": rng}})
        if f.exclude_status:
            must_not.append({"terms": {"status": f.exclude_status}})
        return must, must_not

    def _hits(self, resp) -> list[Hit]:
        return [Hit(h["_id"], h["_score"], {k: v for k, v in h["_source"].items() if k != "embedding"})
                for h in resp["hits"]["hits"]]

    def keyword(self, index, query, k=10, filters=None):
        must, must_not = self._filter_clauses(index, filters)
        resp = self.es.search(index=index, size=k, query={"bool": {
            "must": [{"match": {"search_text": query}}], "filter": must, "must_not": must_not}},
            source_excludes=["embedding"])
        return self._hits(resp)

    def vector(self, index, query, k=10, filters=None):
        if index not in EMBEDDED:
            return []
        must, must_not = self._filter_clauses(index, filters)
        knn = {"field": "embedding", "query_vector": self.embedder.encode([query])[0].tolist(),
               "k": k, "num_candidates": max(100, 4 * k)}
        if must or must_not:
            knn["filter"] = {"bool": {"filter": must, "must_not": must_not}}
        resp = self.es.search(index=index, size=k, knn=knn, source_excludes=["embedding"])
        return self._hits(resp)

    def list_logs(self, filters=None, k=20):
        must, must_not = self._filter_clauses(LOGS_INDEX, filters)
        resp = self.es.search(
            index=LOGS_INDEX,
            size=k,
            query={"bool": {"filter": must, "must_not": must_not}},
            sort=[{"@timestamp": {"order": "asc"}}],
            source_excludes=["embedding"],
        )
        return self._hits(resp)
