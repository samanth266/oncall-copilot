import os

os.environ.setdefault("ONCALL_EMBEDDER", "hash")  # tests never download a model

import pytest

from oncall.config import INCIDENTS_INDEX, LOGS_INDEX, RUNBOOKS_INDEX
from oncall.datagen.generate import generate
from oncall.datagen.scenarios import SCENARIOS
from oncall.embed import get_embedder
from oncall.runbooks import load_all
from oncall.search.base import Filters, hybrid
from oncall.search.fusion import rrf
from oncall.search.local_backend import LocalBackend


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


def test_identity_fields_stay_fixed_within_an_incident():
    import re
    _, _, truth, logs = generate(60, 0.33, seed=3)
    by_id = {l["id"]: l["message"] for l in logs}
    for t in truth:
        nodes = {m for i in t["signal_log_ids"] for m in re.findall(r"es-data-\d+", by_id[i])}
        assert len(nodes) <= 1, f"{t['id']} mentions several nodes: {nodes}"