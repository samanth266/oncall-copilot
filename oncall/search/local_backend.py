"""In-memory backend: Okapi BM25 + brute-force cosine. Same behaviour contract as ESBackend,
so unit tests and the retrieval eval run without Docker. Fine for ~100k docs."""
from __future__ import annotations

import math
import re
from collections import Counter

import numpy as np

from oncall.corpus import EMBEDDED, SERVICE_FIELD
from oncall.config import LOGS_INDEX
from oncall.search.base import Filters, Hit

_TOKEN = re.compile(r"[a-z0-9_]+")


def tokenize(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


class _BM25:
    def __init__(self, texts: list[str], k1: float = 1.2, b: float = 0.75):
        self.k1, self.b = k1, b
        self.tfs = [Counter(tokenize(t)) for t in texts]
        self.lens = np.array([sum(tf.values()) for tf in self.tfs], dtype=np.float32)
        self.avgdl = float(self.lens.mean()) if len(texts) else 0.0
        df = Counter(term for tf in self.tfs for term in tf)
        n = len(texts)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}  # Lucene's BM25 idf
        self.postings: dict[str, list[int]] = {}
        for i, tf in enumerate(self.tfs):
            for t in tf:
                self.postings.setdefault(t, []).append(i)

    def scores(self, query: str) -> dict[int, float]:
        out: dict[int, float] = {}
        for t in set(tokenize(query)):
            idf = self.idf.get(t)
            if idf is None:
                continue
            for i in self.postings[t]:
                f = self.tfs[i][t]
                denom = f + self.k1 * (1 - self.b + self.b * self.lens[i] / self.avgdl)
                out[i] = out.get(i, 0.0) + idf * f * (self.k1 + 1) / denom
        return out


class LocalBackend:
    def __init__(self, corpora: dict[str, list[dict]], embedder):
        self.docs = corpora
        self.embedder = embedder
        self.bm25 = {ix: _BM25([d["search_text"] for d in docs]) for ix, docs in corpora.items()}
        self.vecs = {ix: embedder.encode([d["search_text"] for d in docs])
                     for ix, docs in corpora.items() if ix in EMBEDDED}

    def _allowed(self, index: str, d: dict, f: Filters | None) -> bool:
        if f is None:
            return True
        if f.services:
            v = d.get(SERVICE_FIELD[index])
            vals = v if isinstance(v, list) else [v]
            if not set(vals) & set(f.services):
                return False
        if f.levels and d.get("level") not in f.levels:
            return False
        ts = d.get("@timestamp")
        if f.start and ts and ts < f.start:
            return False
        if f.end and ts and ts > f.end:
            return False
        if f.exclude_status and d.get("status") in f.exclude_status:
            return False
        return True

    def keyword(self, index, query, k=10, filters=None):
        docs = self.docs[index]
        scored = [(i, s) for i, s in self.bm25[index].scores(query).items() if self._allowed(index, docs[i], filters)]
        scored.sort(key=lambda x: -x[1])
        return [Hit(docs[i]["id"], s, docs[i]) for i, s in scored[:k]]

    def vector(self, index, query, k=10, filters=None):
        if index not in self.vecs:
            return []
        docs = self.docs[index]
        q = self.embedder.encode([query])[0]
        sims = self.vecs[index] @ q
        out = []
        for i in np.argsort(-sims):
            if self._allowed(index, docs[i], filters):
                out.append(Hit(docs[i]["id"], float(sims[i]), docs[i]))
                if len(out) == k:
                    break
        return out

    def list_logs(self, filters=None, k=20):
        docs = self.docs[LOGS_INDEX]
        matching = [d for d in docs if self._allowed(LOGS_INDEX, d, filters)]
        matching.sort(key=lambda d: d["@timestamp"])
        return [Hit(d["id"], 0.0, d) for d in matching[:k]]
