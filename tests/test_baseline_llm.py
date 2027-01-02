import json
from types import SimpleNamespace

from evals.baseline_llm import run_baseline_llm
from oncall.config import INCIDENTS_INDEX, LOGS_INDEX, RUNBOOKS_INDEX
from oncall.embed import get_embedder
from oncall.runbooks import load_all
from oncall.search.local_backend import LocalBackend


class FakeLLM:
    def __init__(self, report_arguments):
        self.report_arguments = report_arguments
        self.requests = []
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self.create)
        )

    def create(self, **request):
        self.requests.append(request)
        message = SimpleNamespace(
            tool_calls=[
                SimpleNamespace(
                    function=SimpleNamespace(
                        name="submit_report",
                        arguments=json.dumps(self.report_arguments),
                    )
                )
            ]
        )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message)],
            usage=SimpleNamespace(prompt_tokens=21, completion_tokens=8),
        )


def test_baseline_uses_one_forced_report_call_and_validates_retrieved_ids():
    runbook = next(chunk for chunk in load_all() if chunk.status == "current")
    runbook_doc = runbook.to_doc() | {"search_text": runbook.text}
    log_time = "2026-09-01T00:00:00Z"
    logs = [
        {
            "id": f"log-{number}",
            "@timestamp": log_time,
            "service": "checkout-api",
            "level": "ERROR",
            "message": f"thread pool rejection error signal {number}",
            "search_text": f"thread pool rejection error signal {number}",
        }
        for number in (1, 2)
    ]
    past_incident = {
        "id": "INC-PAST-1",
        "status": "resolved",
        "title": "Thread pool rejection",
        "service": "checkout-api",
        "root_cause": "The worker pool was exhausted.",
        "resolution": "Increase worker capacity.",
        "runbook_id": runbook.runbook_id,
        "search_text": "thread pool rejection worker capacity",
    }
    backend = LocalBackend(
        {
            RUNBOOKS_INDEX: [runbook_doc],
            INCIDENTS_INDEX: [past_incident],
            LOGS_INDEX: logs,
        },
        get_embedder("hash"),
    )
    incident = {
        "id": "INC-TEST",
        "title": "Thread pool rejection",
        "service": "checkout-api",
        "alert_at": log_time,
        "severity": "SEV2",
    }
    report_arguments = {
        "incident_id": incident["id"],
        "root_cause_category": runbook.runbook_id,
        "cause_service": "checkout-api",
        "summary": "The worker pool rejected requests.",
        "evidence": [
            {"log_id": "log-1", "why": "The error records a thread pool rejection."},
            {"log_id": "log-2", "why": "A second rejection confirms the failure."},
        ],
        "impact": [],
        "runbook": runbook.id,
        "similar_incidents": ["INC-PAST-1"],
        "confidence": "medium",
        "next_steps": ["Follow the runbook mitigation."],
    }
    llm = FakeLLM(report_arguments)

    result = run_baseline_llm(incident, backend, llm, "fake-model")

    assert result["report"] == report_arguments
    assert result["violations"] == []
    assert {"log-1", "log-2", runbook.to_doc()["id"], "INC-PAST-1"} <= result["seen_ids"]
    assert result["tool_calls_used"] == 1
    assert result["input_tokens"] == 21
    assert result["output_tokens"] == 8
    assert len(llm.requests) == 1
    request = llm.requests[0]
    assert [tool["function"]["name"] for tool in request["tools"]] == ["submit_report"]
    assert request["tool_choice"]["function"]["name"] == "submit_report"
