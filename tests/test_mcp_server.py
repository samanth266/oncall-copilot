import json
import os

import pytest
from mcp import Client

os.environ.setdefault("ONCALL_EMBEDDER", "hash")

from oncall.config import INCIDENTS_INDEX, LOGS_INDEX, RUNBOOKS_INDEX
from oncall.datagen.generate import generate
from oncall.embed import get_embedder
from oncall.mcp_server import build_server
from oncall.runbooks import load_all
from oncall.search.base import Filters
from oncall.search.es_backend import ESBackend
from oncall.search.local_backend import LocalBackend


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def backend():
    past, _, _, logs = generate(40, 0.33, seed=1)
    corpora = {
        RUNBOOKS_INDEX: [chunk.to_doc() | {"search_text": chunk.text} for chunk in load_all()],
        INCIDENTS_INDEX: [
            incident
            | {"search_text": f"{incident['title']} {incident['root_cause']} {incident['resolution']}"}
            for incident in past
        ],
        LOGS_INDEX: [log | {"search_text": log["message"]} for log in logs],
    }
    return LocalBackend(corpora, get_embedder("hash"))


def test_es_list_logs_uses_time_sort_without_connecting():
    class FakeElasticsearch:
        def search(self, **kwargs):
            self.kwargs = kwargs
            return {
                "hits": {
                    "hits": [
                        {
                            "_id": "log-1",
                            "_score": 1.0,
                            "_source": {"id": "log-1", "@timestamp": "2026-09-01T00:00:00Z"},
                        }
                    ]
                }
            }

    backend = object.__new__(ESBackend)
    backend.es = FakeElasticsearch()
    hits = backend.list_logs(
        Filters(levels=["WARN", "ERROR"], start="2026-09-01T00:00:00Z", end="2026-09-01T01:00:00Z"),
        k=7,
    )

    assert [hit.id for hit in hits] == ["log-1"]
    assert backend.es.kwargs["size"] == 7
    assert backend.es.kwargs["sort"] == [{"@timestamp": {"order": "asc"}}]


async def _call(client, name, arguments):
    result = await client.call_tool(name, arguments)
    if result.structured_content is not None:
        content = result.structured_content
        return content["result"] if isinstance(content, dict) and "result" in content else content
    return [json.loads(item.text) for item in result.content]


@pytest.mark.anyio
async def test_server_exposes_exactly_four_tools(backend, tmp_path):
    server = build_server(backend, tmp_path / "tickets.jsonl")
    async with Client(server, raise_exceptions=True) as client:
        tools = await client.list_tools()

    assert {tool.name for tool in tools.tools} == {
        "search_logs",
        "search_runbooks",
        "find_similar_incidents",
        "create_ticket",
    }


@pytest.mark.anyio
async def test_search_logs_with_empty_query_lists_sorted_warn_and_error(backend, tmp_path):
    server = build_server(backend, tmp_path / "tickets.jsonl")
    args = {
        "start": "2026-09-01T00:00:00Z",
        "end": "2026-09-01T02:00:00Z",
        "k": 50,
    }
    async with Client(server, raise_exceptions=True) as client:
        results = await _call(client, "search_logs", args)

    assert results
    timestamps = [result["timestamp"] for result in results]
    assert timestamps == sorted(timestamps)
    assert all(result["level"] in {"WARN", "ERROR"} for result in results)
    assert all(args["start"] <= result["timestamp"] <= args["end"] for result in results)
    assert all(result["id"] for result in results)


@pytest.mark.anyio
async def test_search_logs_rejects_windows_over_two_hours(backend, tmp_path):
    server = build_server(backend, tmp_path / "tickets.jsonl")
    async with Client(server, raise_exceptions=True) as client:
        result = await client.call_tool(
            "search_logs",
            {"start": "2026-09-01T00:00:00Z", "end": "2026-09-01T02:01:00Z"},
        )

    assert result.is_error is True


@pytest.mark.anyio
async def test_search_logs_rejects_invalid_timestamps_and_large_k(backend, tmp_path):
    server = build_server(backend, tmp_path / "tickets.jsonl")
    invalid_args = [
        {"start": "not-a-date", "end": "2026-09-01T01:00:00Z"},
        {"start": "2026-09-01T01:00:00Z", "end": "2026-09-01T00:00:00Z"},
        {"start": "2026-09-01T00:00:00Z", "end": "2026-09-01T01:00:00Z", "k": 51},
    ]
    async with Client(server, raise_exceptions=True) as client:
        results = [
            await client.call_tool("search_logs", args)
            for args in invalid_args
        ]

    assert all(result.is_error for result in results)


@pytest.mark.anyio
async def test_search_runbooks_excludes_deprecated_by_default(backend, tmp_path):
    server = build_server(backend, tmp_path / "tickets.jsonl")
    async with Client(server, raise_exceptions=True) as client:
        results = await _call(client, "search_runbooks", {"query": "kafka consumer lag", "k": 10})

    assert results
    assert all(result["status"] == "current" for result in results)
    assert all(result["chunk_id"] for result in results)


@pytest.mark.anyio
async def test_find_similar_incidents_returns_resolved_incident_ids(backend, tmp_path):
    server = build_server(backend, tmp_path / "tickets.jsonl")
    async with Client(server, raise_exceptions=True) as client:
        results = await _call(client, "find_similar_incidents", {"query": "kafka consumer lag"})

    assert results
    assert all(result["id"] and result["runbook_id"] for result in results)


@pytest.mark.anyio
async def test_create_ticket_appends_to_local_file(backend, tmp_path):
    tickets_path = tmp_path / "tickets.jsonl"
    server = build_server(backend, tickets_path)
    async with Client(server, raise_exceptions=True) as client:
        result = await _call(
            client,
            "create_ticket",
            {
                "title": "Investigate consumer lag",
                "summary": "Consumer lag persists after the deploy.",
                "severity": "SEV2",
                "evidence_ids": ["log-1", "runbook#diagnosis"],
            },
        )

    ticket = json.loads(tickets_path.read_text(encoding="utf-8"))
    assert result["ticket_id"] == ticket["ticket_id"]
    assert ticket["severity"] == "SEV2"
    assert ticket["evidence_ids"] == ["log-1", "runbook#diagnosis"]


@pytest.mark.anyio
async def test_tool_results_include_ids_and_invalid_severity_is_error(backend, tmp_path):
    server = build_server(backend, tmp_path / "tickets.jsonl")
    async with Client(server, raise_exceptions=True) as client:
        logs = await _call(
            client,
            "search_logs",
            {
                "start": "2026-09-01T00:00:00Z",
                "end": "2026-09-01T02:00:00Z",
                "query": "GET",
            },
        )
        incidents = await _call(client, "find_similar_incidents", {"query": "kafka consumer lag"})
        bad_ticket = await client.call_tool(
            "create_ticket",
            {"title": "bad", "summary": "bad", "severity": "urgent", "evidence_ids": []},
        )

    assert logs and all(log["id"] for log in logs)
    assert incidents and all(incident["id"] for incident in incidents)
    assert bad_ticket.is_error is True
