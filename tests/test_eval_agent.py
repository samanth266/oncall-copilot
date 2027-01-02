import json
from pathlib import Path

import anyio

from evals.eval_agent import (
    _retrieval_result,
    cause_service_correct,
    evidence_hit,
    evidence_precision,
    hallucinated_count,
    load_saved_rows,
    remove_saved_rows,
    pending_cases,
    root_cause_correct,
    run_evaluation,
)
from oncall.config import LOGS_INDEX, RUNBOOKS_INDEX
from oncall.search.base import Hit


def test_root_cause_correct_uses_runbook_category():
    truth = {"runbook_id": "thread-pool-rejection"}

    assert root_cause_correct(
        {"root_cause_category": "thread-pool-rejection"}, truth
    )
    assert not root_cause_correct({"root_cause_category": "es-disk-watermark"}, truth)
    assert not root_cause_correct(None, truth)


def test_cause_service_correct_compares_the_report_service():
    truth = {"cause_service": "orders-db"}

    assert cause_service_correct({"cause_service": "orders-db"}, truth)
    assert not cause_service_correct({"cause_service": "checkout-api"}, truth)
    assert cause_service_correct({"root_cause_category": "thread-pool-rejection"}, truth) is None


def test_evidence_precision_and_hit_use_signal_log_ids():
    truth = {"signal_log_ids": ["signal-1", "signal-2"]}
    report = {
        "evidence": [
            {"log_id": "signal-1"},
            {"log_id": "noise-1"},
            {"log_id": "signal-2"},
        ]
    }

    assert evidence_precision(report, truth) == 2 / 3
    assert evidence_hit(report, truth)
    assert evidence_precision({"evidence": []}, truth) == 0
    assert not evidence_hit({"evidence": []}, truth)
    assert evidence_precision(None, truth) == 0
    assert evidence_precision({"root_cause_category": "thread-pool-rejection"}, truth) is None


def test_hallucinated_count_counts_distinct_unseen_ids():
    assert hallucinated_count(["invented-id", "invented-id", "another-id"]) == 2


def test_retrieval_configs_dedupe_runbooks_and_two_step_appends_log_context():
    class Backend:
        def __init__(self):
            self.queries = []

        def keyword(self, index, query, k, filters=None):
            self.queries.append((index, query))
            if index == LOGS_INDEX:
                return [
                    Hit(
                        "signal-log",
                        1.0,
                        {"message": "thread pool rejected requests"},
                    )
                ]
            return [
                Hit("rb-a-symptoms", 1.0, {"runbook_id": "rb-a", "status": "current"}),
                Hit("rb-a-mitigation", 0.9, {"runbook_id": "rb-a", "status": "current"}),
                Hit("rb-b-symptoms", 0.8, {"runbook_id": "rb-b", "status": "current"}),
            ]

        def vector(self, index, query, k, filters=None):
            return [
                Hit("rb-a-mitigation", 1.0, {"runbook_id": "rb-a", "status": "current"}),
                Hit("rb-a-symptoms", 0.9, {"runbook_id": "rb-a", "status": "current"}),
                Hit("rb-b-symptoms", 0.8, {"runbook_id": "rb-b", "status": "current"}),
            ]

    incident = {
        "id": "INC-TEST",
        "title": "checkout-api timeout",
        "service": "checkout-api",
        "alert_at": "2026-09-01T00:00:00Z",
        "severity": "SEV2",
    }
    backend = Backend()

    single = _retrieval_result(backend, incident, "single_shot")
    two_step = _retrieval_result(backend, incident, "two_step")

    assert single["report"] == {"root_cause_category": "rb-a"}
    assert two_step["report"] == {"root_cause_category": "rb-a"}
    assert backend.queries[0] == (RUNBOOKS_INDEX, incident["title"])
    assert backend.queries[1][0] == LOGS_INDEX
    assert backend.queries[2] == (
        RUNBOOKS_INDEX,
        incident["title"] + "\nthread pool rejected requests",
    )


def test_resume_loads_saved_keys_and_omits_completed_cases(tmp_path):
    path = tmp_path / "agent_eval.jsonl"
    path.write_text(
        json.dumps(
            {
                "config": "agent",
                "run": 1,
                "incident_id": "INC-1053",
                "report": {"root_cause_category": "thread-pool-rejection"},
            }
        )
        + "\n",
        encoding="utf-8",
    )

    rows, completed = load_saved_rows(path)
    pending = list(
        pending_cases(
            [{"id": "INC-1053"}, {"id": "INC-1087"}],
            ["agent"],
            1,
            completed,
        )
    )

    assert len(rows) == 1
    assert pending == [("agent", 1, {"id": "INC-1087"})]


def test_failed_case_is_saved_as_wrong_and_resume_does_not_rerun(tmp_path):
    incident = {
        "id": "INC-TEST",
        "title": "test alert",
        "service": "checkout-api",
        "alert_at": "2026-09-01T00:00:00Z",
        "severity": "SEV2",
    }
    truth = {
        incident["id"]: {
            "runbook_id": "thread-pool-rejection",
            "cause_service": "orders-db",
            "signal_log_ids": ["signal-1"],
        }
    }

    class FailingBackend:
        def __init__(self):
            self.calls = 0

        def keyword(self, *args, **kwargs):
            self.calls += 1
            raise RuntimeError("simulated search failure")

    backend = FailingBackend()
    result_path = Path(tmp_path) / "agent_eval.jsonl"
    run_arguments = (
        [incident],
        truth,
        ["single_shot"],
        1,
        None,
        "retrieval-only",
        backend,
        None,
        result_path,
        tmp_path,
    )

    anyio.run(run_evaluation, *run_arguments)
    rows, _ = load_saved_rows(result_path)
    assert rows[0]["error"] == "RuntimeError: simulated search failure"
    assert rows[0]["metrics"]["root_cause_correct"] is False
    assert backend.calls == 1

    anyio.run(run_evaluation, *run_arguments)

    assert backend.calls == 1
    assert len(result_path.read_text(encoding="utf-8").splitlines()) == 1


def test_rerun_replaces_only_requested_config_and_incident_rows(tmp_path):
    import evals.eval_agent as eval_module

    incident = {
        "id": "INC-TEST",
        "title": "checkout-api timeout",
        "service": "checkout-api",
        "alert_at": "2026-09-01T00:00:00Z",
        "severity": "SEV2",
    }
    saved_path = Path(tmp_path) / "agent_eval.jsonl"
    saved_path.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "config": "single_shot",
                        "run": 1,
                        "incident_id": incident["id"],
                        "report": {"root_cause_category": "old-result"},
                    }
                ),
                json.dumps(
                    {
                        "config": "agent",
                        "run": 1,
                        "incident_id": incident["id"],
                        "report": {"root_cause_category": "preserve-this"},
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    assert remove_saved_rows(saved_path, {incident["id"]}, {"single_shot"}) == 1

    class Backend:
        def keyword(self, index, query, k, filters=None):
            return [
                Hit(
                    "new-runbook#symptoms",
                    1.0,
                    {"runbook_id": "new-runbook", "status": "current"},
                )
            ]

        def vector(self, index, query, k, filters=None):
            return self.keyword(index, query, k, filters)

    anyio.run(
        eval_module.run_evaluation,
        [incident],
        {
            incident["id"]: {
                "runbook_id": "new-runbook",
                "cause_service": "checkout-api",
                "signal_log_ids": [],
            }
        },
        ["single_shot"],
        1,
        None,
        "retrieval-only",
        Backend(),
        None,
        saved_path,
        tmp_path,
    )

    rows, _ = load_saved_rows(saved_path)
    replaced = [
        row for row in rows
        if row["config"] == "single_shot" and row["incident_id"] == incident["id"]
    ]
    preserved = [
        row for row in rows
        if row["config"] == "agent" and row["incident_id"] == incident["id"]
    ]
    assert len(replaced) == 1
    assert replaced[0]["report"] == {"root_cause_category": "new-runbook"}
    assert len(preserved) == 1
    assert preserved[0]["report"]["root_cause_category"] == "preserve-this"


def test_agent_no_memory_config_hides_similar_incidents(tmp_path, monkeypatch):
    import evals.eval_agent as eval_module

    incident = {"id": "INC-TEST"}
    truth = {
        "INC-TEST": {
            "runbook_id": "thread-pool-rejection",
            "cause_service": "checkout-api",
            "signal_log_ids": [],
        }
    }
    captured = {}

    class ClientContext:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *args):
            return False

    async def fake_investigate(*args, **kwargs):
        captured.update(kwargs)
        return {
            "report": None,
            "seen_ids": set(),
            "violations": [],
            "hallucinated_ids": [],
            "tool_calls_used": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "seconds": 0,
        }

    monkeypatch.setattr(eval_module, "Client", lambda server: ClientContext())
    monkeypatch.setattr(eval_module, "investigate", fake_investigate)

    anyio.run(
        eval_module.run_evaluation,
        [incident],
        truth,
        ["agent_no_memory"],
        1,
        object(),
        "fake-model",
        None,
        None,
        Path(tmp_path) / "agent_eval.jsonl",
        tmp_path,
    )

    assert captured["hide_tools"] == {"find_similar_incidents"}
