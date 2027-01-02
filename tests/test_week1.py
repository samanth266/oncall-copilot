import os

os.environ.setdefault("ONCALL_EMBEDDER", "hash")  # tests never download a model

import pytest

from oncall.config import INCIDENTS_INDEX, LOGS_INDEX, RUNBOOKS_INDEX
from oncall.datagen.generate import generate
from oncall.datagen.scenarios import SCENARIOS
from oncall.embed import get_embedder
from oncall.runbooks import load_all
from evals import eval_retrieval
from oncall.search.base import Filters, Hit, hybrid, hybrid_rerank
from oncall.search.fusion import rrf
from oncall.search.local_backend import LocalBackend
from oncall.search.rerank import CrossEncoderReranker, FakeReranker


def test_rrf_prefers_docs_ranked_well_by_both():
    fused = rrf([["a", "b", "c"], ["b", "c", "a"]])
    assert fused[0][0] == "b"
    assert {d for d, _ in fused} == {"a", "b", "c"}


def test_every_scenario_has_a_current_runbook():
    chunks = load_all()
    current = {c.runbook_id for c in chunks if c.status == "current"}
    assert {s.id for s in SCENARIOS} <= current
    assert any(c.status == "deprecated" for c in chunks)  # stale runbooks exist on purpose


def test_generation_is_deterministic_and_open_incidents_hide_answers():
    a = generate(40, 0.33, seed=1)
    b = generate(40, 0.33, seed=1)
    assert a[1] == b[1] and len(a[3]) == len(b[3])
    past, open_, truth, logs = a
    for inc in open_:
        assert "root_cause" not in inc and "runbook_id" not in inc
    log_ids = {l["id"] for l in logs}
    assert all(set(t["signal_log_ids"]) <= log_ids for t in truth)


@pytest.fixture(scope="module")
def backend():
    past, _, _, logs = generate(40, 0.33, seed=1)
    corpora = {
        RUNBOOKS_INDEX: [c.to_doc() | {"search_text": c.text} for c in load_all()],
        INCIDENTS_INDEX: [p | {"search_text": p["title"] + " " + p["root_cause"]} for p in past],
        LOGS_INDEX: [l | {"search_text": l["message"]} for l in logs],
    }
    return LocalBackend(corpora, get_embedder("hash"))


def test_keyword_finds_exact_error_text(backend):
    hits = backend.keyword(RUNBOOKS_INDEX, "flood-stage watermark read-only-allow-delete", 3)
    assert hits[0].doc["runbook_id"] == "es-disk-watermark"


def test_filters(backend):
    hits = backend.keyword(LOGS_INDEX, "client closed request", 50, Filters(services=["auth-svc"], levels=["ERROR"]))
    assert hits and all(h.doc["service"] == "auth-svc" and h.doc["level"] == "ERROR" for h in hits)
    hits = hybrid(backend, RUNBOOKS_INDEX, "kafka consumer lag", 10, Filters(exclude_status=["deprecated"]))
    assert all(h.doc["status"] == "current" for h in hits)


def test_fake_reranker_sorts_and_preserves_hits():
    hits = [
        Hit("one", 0.1, {"search_text": "database timeout"}),
        Hit("two", 0.9, {"search_text": "database connection pool timeout"}),
    ]
    reranked = FakeReranker().rerank("database timeout pool", hits, top_k=2)

    assert [hit.id for hit in reranked] == ["two", "one"]
    assert len(reranked) == len(hits)
    assert reranked[0].score == 3
    assert reranked[0].doc is hits[1].doc


def test_cross_encoder_reranker_passes_pairs_and_replaces_scores(monkeypatch):
    class FakeModel:
        def predict(self, pairs):
            assert pairs == [("database timeout", "first"), ("database timeout", "second")]
            return [0.2, 0.8]

    loaded_models = []
    monkeypatch.setattr("oncall.search.rerank._load_model", lambda name: loaded_models.append(name) or FakeModel())
    reranker = CrossEncoderReranker("test-model")
    hits = [Hit("one", 1.0, {"search_text": "first"}), Hit("two", 2.0, {"search_text": "second"})]

    assert loaded_models == []
    reranked = reranker.rerank("database timeout", hits, top_k=1)

    assert loaded_models == ["test-model"]
    assert [(hit.id, hit.score) for hit in reranked] == [("two", 0.8)]
    assert reranked[0].doc is hits[1].doc


def test_hybrid_rerank_returns_at_most_k_hits(backend):
    hits = hybrid_rerank(backend, FakeReranker(), RUNBOOKS_INDEX, "kafka consumer lag", k=2, pool=10)

    assert len(hits) <= 2
    assert hits


def test_rerank_title_scores_full_query_candidates_by_alert_title(backend, monkeypatch):
    _, open_incidents, truth_rows, _ = generate(40, 0.33, seed=1)
    incident = open_incidents[0]
    truth = {row["id"]: row for row in truth_rows}
    full_query = eval_retrieval._query(backend, incident, "title+logs")
    candidate_queries = []

    class RecordingReranker:
        def __init__(self):
            self.queries = []

        def rerank(self, query, hits, top_k):
            self.queries.append(query)
            return hits[:top_k]

    reranker = RecordingReranker()
    original_hybrid = eval_retrieval.hybrid

    def record_hybrid(search_backend, index, query, k=10, filters=None):
        candidate_queries.append((index, query, k))
        return original_hybrid(search_backend, index, query, k, filters)

    monkeypatch.setattr(eval_retrieval, "hybrid", record_hybrid)
    eval_retrieval.run(
        backend,
        [incident],
        truth,
        strategy="title+logs",
        reranker=reranker,
        rerank_query_mode="title",
    )

    assert all(query == incident["title"] for query in reranker.queries)
    assert len(reranker.queries) == 2
    assert full_query != incident["title"]
    assert (RUNBOOKS_INDEX, full_query, 40) in candidate_queries
    assert (INCIDENTS_INDEX, full_query, 30) in candidate_queries


def test_identity_fields_stay_fixed_within_an_incident():
    import re
    _, _, truth, logs = generate(60, 0.33, seed=3)
    by_id = {l["id"]: l["message"] for l in logs}
    for t in truth:
        nodes = {m for i in t["signal_log_ids"] for m in re.findall(r"es-data-\d+", by_id[i])}
        assert len(nodes) <= 1, f"{t['id']} mentions several nodes: {nodes}"