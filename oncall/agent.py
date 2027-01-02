"""OnCall Copilot agent loop (T10): model turn -> tool turn -> repeat, until the model answers or the budget runs out."""

import argparse
import json
import os
import time
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import anyio
from dotenv import load_dotenv
from mcp import Client
from openai import OpenAI, RateLimitError

from oncall.config import DATA_DIR
from oncall.mcp_server import build_server
from oncall.report import REPORT_TOOL, Report, hallucinated_ids, validate_report
from oncall.runbooks import load_all
from oncall.search.factory import make_backend

# --- Settings ---
# MAX_TOOL_CALLS = 12 ; traces are written to traces/<incident>-<timestamp>.jsonl
MAX_TOOL_CALLS = 12

# --- SYSTEM_PROMPT: my investigation method from T2 ---
#   - Start with search_logs on the alerting service, levels WARN and ERROR, from 30 minutes before to 15 minutes after
#     the alert, with an EMPTY query (that lists the errors instead of guessing words).
#   - If log lines point to another service ("timeout calling X", "upstream X returned 503", "circuit breaker OPEN for X"),
#     search that service the same way.
#   - Routine-looking warnings (deprecated config, "retrying request", "slow request") are usually noise unless they start right at the incident.
#   - Turn the most specific error you found into a short query for search_runbooks and find_similar_incidents.
#   - Cite 2-3 cause-side log ids as evidence and downstream symptoms as impact.
#   - Prefer the #mitigation runbook section and only cite ids that tools returned.
#   - Finish by calling submit_report.
SYSTEM_PROMPT = """You are an on-call engineer investigating an incident.
Start with search_logs on the alerting service, using WARN and ERROR levels in the
window from 30 minutes before to 15 minutes after the alert, with an empty query.
If logs point to another service (for example, "timeout calling X",
"upstream X returned 503", or "circuit breaker OPEN for X"), search that service
the same way. Routine-looking warnings such as deprecated config, retrying
requests, or slow requests are usually noise unless they start at the incident.
Turn the most specific error into a short query for search_runbooks and
find_similar_incidents. Cite 2-3 cause-side log ids as evidence and downstream
symptoms as impact. Prefer the runbook's #mitigation section. Include the cause,
cause service, runbook section (runbook_id#section), similar incidents,
confidence, and next steps. Cite only ids returned by tools, and finish by
calling submit_report; do not provide a free-text final answer."""

# def mcp_tools_to_openai(listed) -> list[dict]: same conversion as step 4 in scripts/try_tool_call.py
def mcp_tools_to_openai(listed) -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.input_schema,
            },
        }
        for tool in listed.tools
    ]

# async def investigate(incident, llm, model, mcp_client, trace_path) -> dict:
#   1. messages = [system prompt, user message with the alert fields: id, title, service, alert_at, severity]
#   2. tools = MCP tools plus REPORT_TOOL; hide create_ticket unless allow_ticket is true
#   3. seen_ids = set(); tool_calls_used = 0; trace = []
#   4. Loop:
#      a. Call the model with messages and tools. If it returns a 429 rate-limit error, wait and retry (up to 3 times).
#         Record the step in the trace: type=model_call, input/output tokens, latency_ms.
#      b. Append the assistant message to messages exactly as returned (message.model_dump(exclude_none=True)),
#         so provider-specific fields are kept.
#      c. If there are no tool calls, ask the model to call submit_report and continue.
#         Stop only when submit_report is accepted or retained after its validation retry.
#      d. For each tool call:
#         - parse the JSON arguments; if they're invalid, send back a tool message saying so (don't crash)
#         - call the tool through the MCP client; use the result text, or the error text if is_error
#         - add every "id"/"chunk_id" found in the structured result to seen_ids
#         - append {"role": "tool", "tool_call_id": ..., "content": result text} to messages
#         - record the step in the trace: type=tool_call, tool name, arguments, result ids, is_error, latency_ms
#         - tool_calls_used += 1
#      e. If tool_calls_used >= MAX_TOOL_CALLS, offer only submit_report and require confidence low.
#   5. Write the trace to a JSONL file (one line per step, last line = report and violations).
#      Return the report, violations, and tool/token counts.
async def investigate(incident, llm, model, mcp_client, trace_path, allow_ticket=False) -> dict:
    alert_fields = ("id", "title", "service", "alert_at", "severity")
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": json.dumps({key: incident[key] for key in alert_fields}),
        },
    ]
    tools = mcp_tools_to_openai(await mcp_client.list_tools())
    if not allow_ticket:
        tools = [
            tool for tool in tools
            if tool["function"]["name"] != "create_ticket"
        ]
    tools.append(REPORT_TOOL)
    available_tool_names = [tool["function"]["name"] for tool in tools]
    runbook_ids = {
        chunk.runbook_id for chunk in load_all() if chunk.status == "current"
    }
    seen_ids = set()
    tool_calls_used = 0
    trace = []
    input_tokens = 0
    output_tokens = 0
    force_final = False
    report_attempts = 0
    final_report = None
    final_violations = []

    while True:
        request = {"model": model, "messages": messages}
        request["tools"] = [REPORT_TOOL] if force_final else tools
        if force_final:
            request["tool_choice"] = {
                "type": "function",
                "function": {"name": "submit_report"},
            }

        started_at = time.perf_counter()
        for attempt in range(4):
            try:
                response = llm.chat.completions.create(**request)
                break
            except RateLimitError:
                if attempt == 3:
                    raise
                time.sleep(2**attempt)
        latency_ms = (time.perf_counter() - started_at) * 1000
        usage = response.usage
        prompt_tokens = usage.prompt_tokens if usage is not None else 0
        completion_tokens = usage.completion_tokens if usage is not None else 0
        input_tokens += prompt_tokens
        output_tokens += completion_tokens
        trace.append(
            {
                "type": "model_call",
                "input_tokens": prompt_tokens,
                "output_tokens": completion_tokens,
                "latency_ms": latency_ms,
            }
        )

        message = response.choices[0].message
        messages.append(message.model_dump(exclude_none=True))
        if not message.tool_calls:
            messages.append(
                {
                    "role": "user",
                    "content": "Finish by calling submit_report with the completed report.",
                }
            )
            continue

        for tool_call in message.tool_calls:
            call_started_at = time.perf_counter()
            arguments_text = tool_call.function.arguments
            print(f"Tool call: {tool_call.function.name} {arguments_text[:200]}")
            try:
                arguments = json.loads(arguments_text)
                if not isinstance(arguments, dict):
                    raise ValueError("Tool arguments must be a JSON object")
            except (json.JSONDecodeError, TypeError, ValueError) as exc:
                arguments = None
                result_ids = []
                is_error = True
                result_text = f"Invalid JSON tool arguments: {exc}"
            else:
                if tool_call.function.name == "submit_report":
                    report_attempts += 1
                    try:
                        candidate_report = Report(**arguments)
                    except TypeError as exc:
                        if report_attempts >= 2:
                            raise ValueError(f"Could not parse submitted report: {exc}") from exc
                        result_ids = []
                        is_error = True
                        result_text = f"Invalid report fields: {exc}"
                    else:
                        if force_final:
                            candidate_report.confidence = "low"
                        violations = validate_report(
                            candidate_report, seen_ids, runbook_ids
                        )
                        result_ids = []
                        is_error = bool(violations)
                        if violations and report_attempts == 1:
                            result_text = (
                                "Report validation failed:\n"
                                + "\n".join(f"- {violation}" for violation in violations)
                            )
                        else:
                            final_violations = violations
                            if violations:
                                invalid_ids = set(
                                    hallucinated_ids(candidate_report, seen_ids)
                                )
                                candidate_report.evidence = [
                                    entry for entry in candidate_report.evidence
                                    if entry.get("log_id") not in invalid_ids
                                ]
                                candidate_report.impact = [
                                    entry for entry in candidate_report.impact
                                    if entry.get("log_id") not in invalid_ids
                                ]
                                candidate_report.similar_incidents = [
                                    incident_id
                                    for incident_id in candidate_report.similar_incidents
                                    if incident_id not in invalid_ids
                                ]
                                if candidate_report.runbook in invalid_ids:
                                    candidate_report.runbook = ""
                                final_violations = list(
                                    dict.fromkeys(
                                        violations
                                        + validate_report(
                                            candidate_report, seen_ids, runbook_ids
                                        )
                                    )
                                )
                            final_report = candidate_report
                            result_text = json.dumps(
                                {
                                    "report": asdict(candidate_report),
                                    "violations": final_violations,
                                },
                                ensure_ascii=False,
                            )
                elif tool_call.function.name not in available_tool_names:
                    result_ids = []
                    is_error = True
                    result_text = (
                        f"Unknown tool '{tool_call.function.name}'. Available tools: "
                        f"{', '.join(available_tool_names)}."
                    )
                else:
                    try:
                        result = await mcp_client.call_tool(tool_call.function.name, arguments)
                    except Exception as exc:
                        result_ids = []
                        is_error = True
                        result_text = f"Tool call failed: {exc}"
                    else:
                        is_error = result.is_error
                        structured_result = result.structured_content

                        result_ids = []
                        pending = [structured_result] if structured_result is not None else []
                        while pending:
                            value = pending.pop()
                            if isinstance(value, dict):
                                for key, child in value.items():
                                    if key in {"id", "chunk_id"} and isinstance(child, str):
                                        seen_ids.add(child)
                                        result_ids.append(child)
                                    if isinstance(child, (dict, list)):
                                        pending.append(child)
                            elif isinstance(value, list):
                                pending.extend(value)

                        text_parts = [
                            item.text
                            for item in result.content
                            if getattr(item, "text", None) is not None
                        ]
                        if is_error:
                            result_text = "\n".join(text_parts)
                            if not result_text and structured_result is not None:
                                result_text = json.dumps(structured_result, ensure_ascii=False)
                            if not result_text:
                                result_text = "Tool returned an error without details."
                        elif structured_result is not None:
                            result_text = json.dumps(structured_result, ensure_ascii=False)
                        else:
                            result_text = "\n".join(text_parts)

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": result_text,
                }
            )
            call_latency_ms = (time.perf_counter() - call_started_at) * 1000
            trace.append(
                {
                    "type": "tool_call",
                    "name": tool_call.function.name,
                    "arguments": arguments if arguments is not None else arguments_text,
                    "result_ids": result_ids,
                    "is_error": is_error,
                    "latency_ms": call_latency_ms,
                }
            )
            tool_calls_used += 1

            if final_report is not None:
                break

            if tool_calls_used >= MAX_TOOL_CALLS:
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Tool budget used. Submit your final report now by calling "
                            "submit_report, and set confidence to low."
                        ),
                    }
                )
                force_final = True
                break

        if final_report is not None:
            break

    trace_path = Path(trace_path)
    trace_path.parent.mkdir(parents=True, exist_ok=True)
    report_data = asdict(final_report)
    trace.append(
        {
            "type": "final_report",
            "report": report_data,
            "violations": final_violations,
        }
    )
    with trace_path.open("w", encoding="utf-8") as trace_file:
        for step in trace:
            trace_file.write(json.dumps(step, ensure_ascii=False) + "\n")

    return {
        "incident_id": incident["id"],
        "report": report_data,
        "final_answer": json.dumps(report_data, ensure_ascii=False),
        "violations": final_violations,
        "tool_calls_used": tool_calls_used,
        "seen_ids": seen_ids,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
    }

# main():
#   - arguments: incident id (default INC-1053), optional --allow-ticket
#   - read that incident from data/generated/open_incidents.jsonl, keeping ONLY the alert fields
#   - load .env, create the OpenAI client, build the MCP server with the Elasticsearch backend, open an in-memory Client
#   - run investigate(); print every tool call as it happens (name + short args), then the report as JSON,
#     the tool calls used, the tokens, and the trace file path
async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("incident_id", nargs="?", default="INC-1053")
    parser.add_argument("--allow-ticket", action="store_true")
    args = parser.parse_args()

    incident_fields = ("id", "title", "service", "alert_at", "severity")
    incidents_path = DATA_DIR / "generated" / "open_incidents.jsonl"
    with incidents_path.open(encoding="utf-8") as incident_file:
        for line in incident_file:
            row = json.loads(line)
            if row.get("id") == args.incident_id:
                incident = {key: row[key] for key in incident_fields}
                break
        else:
            raise ValueError(f"Open incident not found: {args.incident_id}")

    load_dotenv()
    llm = OpenAI(
        base_url=os.getenv("ONCALL_LLM_BASE_URL"),
        api_key=os.getenv("ONCALL_LLM_API_KEY"),
    )
    model = os.getenv("ONCALL_MODEL")
    backend = make_backend("es")
    server = build_server(backend, DATA_DIR / "tickets.jsonl")
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    trace_path = DATA_DIR.parent / "traces" / f"{incident['id']}-{timestamp}.jsonl"

    async with Client(server) as mcp_client:
        result = await investigate(
            incident,
            llm,
            model,
            mcp_client,
            trace_path,
            allow_ticket=args.allow_ticket,
        )

    print(json.dumps(result["report"], indent=2, ensure_ascii=False))
    print(f"Tool calls used: {result['tool_calls_used']}")
    print(f"Tokens: input={result['input_tokens']}, output={result['output_tokens']}")
    print(f"Trace: {trace_path}")


if __name__ == "__main__":
    anyio.run(main)