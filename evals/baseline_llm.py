"""Single-shot RAG baseline: retrieve context once and force one report call."""

from __future__ import annotations

import json
import time
from dataclasses import asdict

from evals.eval_retrieval import _window
from oncall.agent import rate_limited_chat_completion
from oncall.config import INCIDENTS_INDEX, LOGS_INDEX, RUNBOOKS_INDEX
from oncall.report import REPORT_TOOL, Report, hallucinated_ids, validate_report
from oncall.runbooks import load_all
from oncall.search.base import Filters, hybrid


def run_baseline_llm(incident, backend, llm, model) -> dict:
    started_at = time.perf_counter()
    alert_fields = ("id", "title", "service", "alert_at", "severity")
    alert = {key: incident[key] for key in alert_fields}

    log_hits = backend.keyword(
        LOGS_INDEX,
        f"{incident['title']} error exception failed",
        5,
        _window(incident),
    )
    query = incident["title"] + "\n" + "\n".join(
        hit.doc["message"] for hit in log_hits
    )
    runbook_hits = hybrid(
        backend,
        RUNBOOKS_INDEX,
        query,
        5,
        Filters(exclude_status=["deprecated"]),
    )
    incident_hits = hybrid(
        backend,
        INCIDENTS_INDEX,
        query,
        3,
        Filters(exclude_status=["open"]),
    )
    incident_hits = [
        hit for hit in incident_hits if hit.doc.get("status") == "resolved"
    ][:3]

    seen_ids = {hit.id for hit in log_hits}
    seen_ids.update(hit.id for hit in runbook_hits)
    seen_ids.update(hit.id for hit in incident_hits)
    context = {
        "alert": alert,
        "logs": [
            {
                "id": hit.id,
                "timestamp": hit.doc["@timestamp"],
                "service": hit.doc["service"],
                "level": hit.doc["level"],
                "message": hit.doc["message"][:300],
            }
            for hit in log_hits
        ],
        "runbooks": [
            {
                "chunk_id": hit.id,
                "runbook_id": hit.doc["runbook_id"],
                "title": hit.doc["title"],
                "section": hit.doc["section"],
                "text": hit.doc["text"][:800],
            }
            for hit in runbook_hits
        ],
        "similar_incidents": [
            {
                "id": hit.id,
                "title": hit.doc["title"],
                "service": hit.doc["service"],
                "root_cause": hit.doc["root_cause"],
                "resolution": hit.doc["resolution"],
                "runbook_id": hit.doc["runbook_id"],
            }
            for hit in incident_hits
        ],
    }
    response = rate_limited_chat_completion(
        llm,
        {
            "model": model,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Investigate the alert using only the supplied evidence. "
                        "Cite 2-3 cause-side log ids as evidence, describe downstream "
                        "symptoms as impact, prefer the runbook #mitigation section, "
                        "and submit the report by calling submit_report."
                    ),
                },
                {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
            ],
            "tools": [REPORT_TOOL],
            "tool_choice": {
                "type": "function",
                "function": {"name": "submit_report"},
            },
        },
    )

    message = response.choices[0].message
    tool_calls = message.tool_calls or []
    if len(tool_calls) != 1 or tool_calls[0].function.name != "submit_report":
        raise ValueError("Baseline model did not return exactly one submit_report call")
    try:
        arguments = json.loads(tool_calls[0].function.arguments)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError(f"Baseline returned invalid report JSON: {exc}") from exc
    if not isinstance(arguments, dict):
        raise ValueError("Baseline report arguments must be a JSON object")
    try:
        report = Report(**arguments)
    except TypeError as exc:
        raise ValueError(f"Baseline report fields are invalid: {exc}") from exc

    runbook_ids = {
        chunk.runbook_id for chunk in load_all() if chunk.status == "current"
    }
    violations = validate_report(report, seen_ids, runbook_ids)
    report_data = asdict(report)
    usage = getattr(response, "usage", None)
    cost = getattr(usage, "cost", None)
    if not isinstance(cost, (int, float)):
        cost = None
    return {
        "incident_id": incident["id"],
        "report": report_data,
        "seen_ids": seen_ids,
        "violations": violations,
        "hallucinated_ids": hallucinated_ids(report, seen_ids),
        "tool_calls_used": 1,
        "input_tokens": getattr(usage, "prompt_tokens", 0) or 0,
        "output_tokens": getattr(usage, "completion_tokens", 0) or 0,
        "seconds": time.perf_counter() - started_at,
        "cost": cost,
    }
