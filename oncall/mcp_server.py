"""MCP tools for searching incident evidence and writing local tickets."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from oncall.config import DATA_DIR, INCIDENTS_INDEX, LOGS_INDEX, RUNBOOKS_INDEX
from oncall.search.base import Filters, SearchBackend, hybrid
from oncall.search.factory import make_backend


def _parse_timestamp(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ToolError(f"Invalid ISO timestamp: {value}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iso_timestamp(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def build_server(backend: SearchBackend, tickets_path: Path) -> MCPServer:
    """Create a server around an injected backend so tools can be tested offline."""
    mcp = MCPServer("oncall-copilot")

    @mcp.tool()
    def search_logs(
        start: str,
        end: str,
        query: str = "",
        service: str | None = None,
        levels: list[str] | None = None,
        k: int = 20,
    ) -> list[dict[str, str]]:
        """Search logs during an ISO time window, or list WARN/ERROR lines when query is empty.

        Use this to investigate an alert's time window; for example, search for
        query="timeout calling order-db" around the alert timestamp.
        """
        if k < 1 or k > 50:
            raise ToolError("k must be between 1 and 50")
        start_at = _parse_timestamp(start)
        end_at = _parse_timestamp(end)
        if end_at <= start_at:
            raise ToolError("end must be later than start")
        if end_at - start_at > timedelta(hours=2):
            raise ToolError("time window is too large; maximum is 2 hours")

        effective_levels = levels
        if not query.strip() and not effective_levels:
            effective_levels = ["WARN", "ERROR"]
        filters = Filters(
            services=[service] if service else None,
            levels=effective_levels,
            start=_iso_timestamp(start_at),
            end=_iso_timestamp(end_at),
        )
        if query.strip():
            hits = backend.keyword(LOGS_INDEX, query.strip(), k, filters)
        else:
            hits = backend.list_logs(filters, k)
        return [
            {
                "id": hit.id,
                "timestamp": hit.doc["@timestamp"],
                "service": hit.doc["service"],
                "level": hit.doc["level"],
                "message": hit.doc["message"][:300],
            }
            for hit in hits
        ]

    @mcp.tool()
    def search_runbooks(
        query: str,
        k: int = 5,
        include_deprecated: bool = False,
    ) -> list[dict[str, str]]:
        """Find diagnosis or mitigation steps in runbooks.

        Use after logs suggest a likely cause; for example, search for
        query="database connection pool exhausted".
        """
        filters = Filters(exclude_status=[] if include_deprecated else ["deprecated"])
        hits = hybrid(backend, RUNBOOKS_INDEX, query, k, filters)
        return [
            {
                "chunk_id": hit.id,
                "runbook_id": hit.doc["runbook_id"],
                "title": hit.doc["title"],
                "section": hit.doc["section"],
                "status": hit.doc["status"],
                "last_reviewed": hit.doc["last_reviewed"],
                "text": hit.doc["text"][:800],
            }
            for hit in hits
        ]

    @mcp.tool()
    def find_similar_incidents(
        query: str,
        k: int = 5,
        service: str | None = None,
    ) -> list[dict[str, str]]:
        """Find resolved incidents with a similar symptom or cause.

        Use to compare an active investigation with past postmortems; for example,
        query="consumer lag after slow downstream calls".
        """
        filters = Filters(
            services=[service] if service else None,
            exclude_status=["open"],
        )
        hits = hybrid(backend, INCIDENTS_INDEX, query, k, filters)
        return [
            {
                "id": hit.id,
                "title": hit.doc["title"],
                "service": hit.doc["service"],
                "root_cause": hit.doc["root_cause"],
                "resolution": hit.doc["resolution"],
                "runbook_id": hit.doc["runbook_id"],
            }
            for hit in hits
            if hit.doc.get("status") == "resolved"
        ]

    @mcp.tool()
    def create_ticket(
        title: str,
        summary: str,
        severity: str,
        evidence_ids: list[str],
    ) -> dict[str, str]:
        """Write a proposed incident ticket to the local ticket file.

        Use after a grounded investigation when a follow-up ticket is useful; for
        example, include the log and runbook IDs that support the summary.
        """
        if severity not in {"SEV1", "SEV2", "SEV3"}:
            raise ToolError("severity must be SEV1, SEV2, or SEV3")

        ticket_id = f"TICKET-{uuid4().hex[:12]}"
        ticket = {
            "ticket_id": ticket_id,
            "title": title,
            "summary": summary,
            "severity": severity,
            "evidence_ids": evidence_ids,
        }
        path = Path(tickets_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as ticket_file:
            ticket_file.write(json.dumps(ticket, ensure_ascii=False) + "\n")
        return {"ticket_id": ticket_id}

    return mcp


def main() -> None:
    backend = make_backend(os.getenv("ONCALL_BACKEND", "es"))
    server = build_server(backend, DATA_DIR / "tickets.jsonl")
    transport = os.getenv("ONCALL_MCP_TRANSPORT", "stdio").lower()
    if transport == "stdio":
        server.run(transport="stdio")
    elif transport == "http":
        server.run(
            transport="streamable-http",
            host=os.getenv("ONCALL_MCP_HOST", "0.0.0.0"),
            port=int(os.getenv("ONCALL_MCP_PORT", "8000")),
        )
    else:
        raise ValueError(f"Unsupported ONCALL_MCP_TRANSPORT: {transport}")


if __name__ == "__main__":
    main()
