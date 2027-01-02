import json
import os
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

os.environ.setdefault("ONCALL_EMBEDDER", "hash")

import oncall.agent as agent_module
from oncall.agent import investigate, rate_limited_chat_completion
from oncall.config import INCIDENTS_INDEX, LOGS_INDEX, RUNBOOKS_INDEX
from oncall.datagen.generate import generate
from oncall.embed import get_embedder
from oncall.mcp_server import build_server
from oncall.runbooks import load_all
from oncall.search.base import Filters, hybrid
from oncall.search.local_backend import LocalBackend
from mcp import Client


class FakeMessage:
    def __init__(self, payload):
        self.payload = payload
        self.content = payload.get("content")
        self.tool_calls = [
            SimpleNamespace(
                id=call["id"],
                function=SimpleNamespace(**call["function"]),
            )
            for call in payload.get("tool_calls", [])
        ]

    def model_dump(self, exclude_none=False):
        if exclude_none:
            return {key: value for key, value in self.payload.items() if value is not None}
        return self.payload


class FakeLLM:
    def __init__(self, responses):
        self.responses = responses
        self.requests = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.requests.append(kwargs)
        message = FakeMessage(self.responses.pop(0))
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message)],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
        )


def tool_call_response(call_id, name, arguments):
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps(arguments),
                },
            }
        ],
    }


class RecordingMCPClient:
    def __init__(self, client, failing_tools=()):
        self.client = client
        self.failing_tools = list(failing_tools)
        self.called_tools = []

    async def list_tools(self):
        return await self.client.list_tools()

    async def call_tool(self, name, arguments):
        self.called_tools.append(name)
        if name in self.failing_tools:
            self.failing_tools.remove(name)
            raise RuntimeError(f"simulated {name} failure")
        return await self.client.call_tool(name, arguments)


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _build_agent_case(tmp_path):
    past, _, _, logs = generate(40, 0.33, seed=1)
    corpora = {
        RUNBOOKS_INDEX: [chunk.to_doc() | {"search_text": chunk.text} for chunk in load_all()],
        INCIDENTS_INDEX: [
            incident
            | {
                "search_text": (
                    f"{incident['title']} {incident['root_cause']} {incident['resolution']}"
                )
            }
            for incident in past
        ],
        LOGS_INDEX: [log | {"search_text": log["message"]} for log in logs],
    }
    backend = LocalBackend(corpora, get_embedder("hash"))
    matching_log = next(log for log in logs if log["level"] in {"WARN", "ERROR"})
    alert_at = datetime.fromisoformat(matching_log["@timestamp"].replace("Z", "+00:00"))
    start = (alert_at - timedelta(minutes=30)).isoformat().replace("+00:00", "Z")
    end = (alert_at + timedelta(minutes=15)).isoformat().replace("+00:00", "Z")
    arguments = {
        "start": start,
        "end": end,
        "query": "",
        "service": matching_log["service"],
        "levels": ["WARN", "ERROR"],
    }
    matching_logs = sorted(
        [
            log
            for log in logs
        if log["service"] == matching_log["service"]
        and log["level"] in {"WARN", "ERROR"}
            and start <= log["@timestamp"] <= end
        ],
        key=lambda log: log["@timestamp"],
    )[:20]
    expected_ids = {log["id"] for log in matching_logs}
    runbook_hits = hybrid(
        backend,
        RUNBOOKS_INDEX,
        "thread pool rejection",
        k=5,
        filters=Filters(exclude_status=["deprecated"]),
    )
    runbook_hit = runbook_hits[0]
    incident = {
        "id": "INC-TEST",
        "title": "Generated offline test incident",
        "service": matching_log["service"],
        "alert_at": matching_log["@timestamp"],
        "severity": "SEV2",
    }
    report_arguments = {
        "incident_id": incident["id"],
        "root_cause_category": runbook_hit.doc["runbook_id"],
        "cause_service": matching_log["service"],
        "summary": "The selected logs show the incident symptoms.",
        "evidence": [
            {"log_id": log["id"], "why": "A warning or error occurred in the alert window."}
            for log in matching_logs[:2]
        ],
        "impact": [],
        "runbook": runbook_hit.id,
        "similar_incidents": [],
        "confidence": "medium",
        "next_steps": ["Follow the runbook mitigation."],
    }
    server = build_server(backend, tmp_path / "tickets.jsonl")
    trace_path = tmp_path / "traces" / "INC-TEST.jsonl"
    return incident, arguments, expected_ids, report_arguments, server, trace_path


def _investigation_responses(arguments, report_arguments, extra_calls=()):
    responses = []
    for call_id, name, call_arguments in extra_calls:
        responses.append(tool_call_response(call_id, name, call_arguments))
    responses.extend(
        [
            tool_call_response("call-search-logs", "search_logs", arguments),
            tool_call_response(
                "call-search-runbooks",
                "search_runbooks",
                {"query": "thread pool rejection"},
            ),
            tool_call_response("call-submit-report", "submit_report", report_arguments),
        ]
    )
    return responses


@pytest.mark.anyio
async def test_agent_finishes_with_submit_report_and_hides_create_ticket_by_default(tmp_path):
    incident, arguments, expected_ids, report_arguments, server, trace_path = (
        _build_agent_case(tmp_path)
    )
    fake_llm = FakeLLM(_investigation_responses(arguments, report_arguments))

    async with Client(server, raise_exceptions=True) as mcp_client:
        result = await investigate(
            incident, fake_llm, "fake-model", mcp_client, trace_path
        )

    assert result["report"] == report_arguments
    assert result["seen_ids"]
    assert result["hallucinated_ids"] == []
    assert result["input_tokens"] == 30
    assert result["output_tokens"] == 15
    assert result["seconds"] >= 0
    assert set(entry["log_id"] for entry in result["report"]["evidence"]) <= expected_ids
    assert len(fake_llm.requests) == 3
    offered_tools = {
        tool["function"]["name"] for tool in fake_llm.requests[0]["tools"]
    }
    assert "submit_report" in offered_tools
    assert "create_ticket" not in offered_tools
    trace_lines = trace_path.read_text(encoding="utf-8").splitlines()
    assert json.loads(trace_lines[-1]) == {
        "type": "final_report",
        "report": report_arguments,
        "violations": [],
    }


@pytest.mark.anyio
async def test_hidden_tool_is_not_offered_or_named_in_system_prompt(tmp_path):
    incident, arguments, _, report_arguments, server, trace_path = _build_agent_case(tmp_path)
    fake_llm = FakeLLM(_investigation_responses(arguments, report_arguments))

    async with Client(server, raise_exceptions=True) as mcp_client:
        await investigate(
            incident,
            fake_llm,
            "fake-model",
            mcp_client,
            trace_path,
            hide_tools={"find_similar_incidents"},
        )

    offered_tools = {
        tool["function"]["name"] for tool in fake_llm.requests[0]["tools"]
    }
    system_prompt = fake_llm.requests[0]["messages"][0]["content"]
    assert "find_similar_incidents" not in offered_tools
    assert "find_similar_incidents" not in system_prompt
    assert "search_runbooks" in system_prompt


@pytest.mark.anyio
async def test_unknown_tool_returns_error_then_agent_continues_to_submit_report(tmp_path):
    incident, arguments, _, report_arguments, server, trace_path = _build_agent_case(tmp_path)
    fake_llm = FakeLLM(
        _investigation_responses(
            arguments,
            report_arguments,
            [("call-unknown-tool", "not_a_tool", {})],
        )
    )

    async with Client(server, raise_exceptions=True) as client:
        available_names = [
            tool.name
            for tool in (await client.list_tools()).tools
            if tool.name != "create_ticket"
        ] + ["submit_report"]
        mcp_client = RecordingMCPClient(client)
        result = await investigate(
            incident, fake_llm, "fake-model", mcp_client, trace_path
        )

    assert result["tool_calls_used"] == 4
    assert mcp_client.called_tools == ["search_logs", "search_runbooks"]
    assert len(fake_llm.requests) == 4
    unknown_tool_message = next(
        message
        for message in fake_llm.requests[0]["messages"]
        if message.get("tool_call_id") == "call-unknown-tool"
    )
    assert unknown_tool_message["content"] == (
        "Unknown tool 'not_a_tool'. Available tools: "
        f"{', '.join(available_names)}."
    )
    assert result["report"] == report_arguments


@pytest.mark.anyio
async def test_call_tool_exception_is_returned_to_model_and_investigation_continues(tmp_path):
    incident, arguments, _, report_arguments, server, trace_path = _build_agent_case(tmp_path)
    responses = _investigation_responses(arguments, report_arguments)
    responses.insert(
        0,
        tool_call_response("call-failed-logs", "search_logs", arguments),
    )
    fake_llm = FakeLLM(responses)

    async with Client(server, raise_exceptions=True) as client:
        mcp_client = RecordingMCPClient(client, failing_tools={"search_logs"})
        result = await investigate(
            incident, fake_llm, "fake-model", mcp_client, trace_path
        )

    assert result["report"] == report_arguments
    assert mcp_client.called_tools == [
        "search_logs",
        "search_logs",
        "search_runbooks",
    ]
    failed_tool_message = next(
        message
        for message in fake_llm.requests[0]["messages"]
        if message.get("tool_call_id") == "call-failed-logs"
    )
    assert failed_tool_message["content"] == (
        "Tool call failed: simulated search_logs failure"
    )


@pytest.mark.anyio
async def test_report_validation_error_allows_one_corrected_submission(tmp_path):
    incident, arguments, _, report_arguments, server, trace_path = _build_agent_case(tmp_path)
    bad_report = {
        **report_arguments,
        "evidence": [
            {"log_id": "invented-log-id", "why": "This id was not retrieved."}
        ],
    }
    responses = _investigation_responses(arguments, bad_report)
    responses.append(
        tool_call_response("call-corrected-report", "submit_report", report_arguments)
    )
    fake_llm = FakeLLM(responses)

    async with Client(server, raise_exceptions=True) as mcp_client:
        result = await investigate(
            incident, fake_llm, "fake-model", mcp_client, trace_path
        )

    assert result["report"] == report_arguments
    assert result["violations"] == []
    assert len(fake_llm.requests) == 4
    validation_message = next(
        message
        for message in fake_llm.requests[0]["messages"]
        if message.get("tool_call_id") == "call-submit-report"
    )
    assert "invented-log-id" in validation_message["content"]


@pytest.mark.anyio
async def test_second_invalid_report_is_kept_with_hallucinated_ids_removed(tmp_path):
    incident, arguments, _, report_arguments, server, trace_path = _build_agent_case(tmp_path)
    invalid_report = {
        **report_arguments,
        "evidence": [
            report_arguments["evidence"][0],
            {"log_id": "invented-log-id", "why": "This id was not retrieved."},
        ],
    }
    responses = _investigation_responses(arguments, invalid_report)
    responses.append(
        tool_call_response("call-second-report", "submit_report", invalid_report)
    )
    fake_llm = FakeLLM(responses)

    async with Client(server, raise_exceptions=True) as mcp_client:
        result = await investigate(
            incident, fake_llm, "fake-model", mcp_client, trace_path
        )

    assert result["report"]["evidence"] == [report_arguments["evidence"][0]]
    assert result["hallucinated_ids"] == ["invented-log-id"]
    assert any("invented-log-id" in item for item in result["violations"])
    trace_record = json.loads(trace_path.read_text(encoding="utf-8").splitlines()[-1])
    assert trace_record["report"] == result["report"]
    assert trace_record["violations"] == result["violations"]


@pytest.mark.anyio
async def test_budget_forces_submit_report_with_low_confidence(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_module, "MAX_TOOL_CALLS", 2)
    incident, arguments, _, report_arguments, server, trace_path = _build_agent_case(tmp_path)
    first_response = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            tool_call_response("call-search-logs", "search_logs", arguments)[
                "tool_calls"
            ][0],
            tool_call_response(
                "call-search-runbooks",
                "search_runbooks",
                {"query": "thread pool rejection"},
            )["tool_calls"][0],
        ],
    }
    fake_llm = FakeLLM(
        [
            first_response,
            tool_call_response("call-submit-report", "submit_report", report_arguments),
        ]
    )

    async with Client(server, raise_exceptions=True) as mcp_client:
        result = await investigate(
            incident, fake_llm, "fake-model", mcp_client, trace_path
        )

    assert result["report"]["confidence"] == "low"
    forced_request = fake_llm.requests[1]
    assert [tool["function"]["name"] for tool in forced_request["tools"]] == [
        "submit_report"
    ]
    assert forced_request["tool_choice"]["function"]["name"] == "submit_report"


def test_rate_limited_chat_completion_waits_for_the_next_minute_slot(monkeypatch):
    now = [0.0]
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(agent_module.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(agent_module.time, "sleep", sleep)
    monkeypatch.setenv("ONCALL_LLM_RPM", "1")
    agent_module._LLM_REQUEST_TIMES.clear()

    class Client:
        def __init__(self):
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=lambda **kwargs: kwargs)
            )

    llm = Client()
    assert rate_limited_chat_completion(llm, {"model": "fake"}) == {"model": "fake"}
    assert rate_limited_chat_completion(llm, {"model": "fake"}) == {"model": "fake"}
    assert sleeps == [60.0]


def test_rate_limited_chat_completion_retries_rate_limit(monkeypatch):
    now = [0.0]
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    class FakeRateLimitError(Exception):
        pass

    monkeypatch.setattr(agent_module.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(agent_module.time, "sleep", sleep)
    monkeypatch.setattr(agent_module, "RateLimitError", FakeRateLimitError)
    monkeypatch.setenv("ONCALL_LLM_RPM", "14")
    agent_module._LLM_REQUEST_TIMES.clear()

    class Client:
        def __init__(self):
            self.calls = 0
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self.create)
            )

        def create(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise FakeRateLimitError()
            return kwargs

    llm = Client()
    assert rate_limited_chat_completion(llm, {"model": "fake"}) == {"model": "fake"}
    assert llm.calls == 2
    assert sleeps == [1]
