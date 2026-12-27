# OnCall Copilot — project instructions for GitHub Copilot

## What this project is
OnCall Copilot is an agentic RAG system for incident triage. Given an alert (a symptom such as
"checkout-api request timeouts"), an LLM agent investigates by calling tools that search logs,
past incidents and runbooks, then writes a root-cause report in which every claim cites a log id,
incident id or runbook section that a tool actually returned.

It is a portfolio project. The owner is learning by building: he writes the core logic himself and
uses Copilot for boilerplate, review, explanation and tests. Respect that split (see "How to help").

Full design: `docs/DESIGN.md`. Task list and ownership: `docs/TASKS.md`.

## Architecture (data flows top to bottom)
1. Open incident (alert title, service, time) is the agent's only input.
2. Agent loop (`oncall/agent.py`), hand-written, four stages: plan → investigate → verify → report.
   Max 12 tool calls. Query rewriting before runbook/incident searches. One reflection turn in verify.
3. MCP client → MCP server (`oncall/mcp_server.py`) with 4 tools:
   `search_logs`, `search_runbooks`, `find_similar_incidents`, `create_ticket`.
4. Search layer (`oncall/search/`): BM25 + kNN fused with RRF (`fusion.py`), optional cross-encoder
   re-ranking (`rerank.py`). Two backends behind one interface: `ESBackend` and `LocalBackend`.
5. Elasticsearch 9.x indices: `oncall-logs` (BM25 only), `oncall-incidents`, `oncall-runbooks` (hybrid).
6. Output: a report validated by `oncall/report.py` (schema + citation rules).
7. Every run writes a JSONL trace and OpenTelemetry spans exported to Arize Phoenix.

## Stack
- Python 3.11+, `pytest`, dataclasses and type hints everywhere.
- Elasticsearch 9.x with `elasticsearch-py` 9.x. Docker Compose for local services.
- Embeddings: `sentence-transformers/all-MiniLM-L6-v2` (384 dims). Re-ranker: `BAAI/bge-reranker-base`.
- MCP Python SDK **v2** (spec 2026-07-28). Use only the official v2 docs at https://py.sdk.modelcontextprotocol.io/.
- LLM is configurable via `ONCALL_MODEL` behind a thin provider adapter (local Ollama or an API).
- Tracing: OpenTelemetry with GenAI semantic-convention attributes, exported over OTLP to Phoenix.

## Repository layout
```
oncall/datagen/     synthetic scenarios + generator (writes data/generated/)
oncall/runbooks.py  markdown runbooks -> section chunks (id: runbook-id#section)
oncall/embed.py     MiniLM embedder; HashEmbedder for offline tests (not semantic)
oncall/search/      base.py (Filters, Hit, hybrid), fusion.py (RRF), rerank.py,
                    local_backend.py, es_backend.py, factory.py, cli.py
oncall/corpus.py    which fields are searched/embedded per index
oncall/ingest.py    load everything into Elasticsearch
oncall/mcp_server.py, oncall/agent.py, oncall/report.py, oncall/trace.py   (week 2)
evals/              eval_retrieval.py (week 1), eval_agent.py (week 3), results/ (gitignored)
data/runbooks/      18 runbooks (16 current, 2 deprecated on purpose)
tests/              offline unit tests
```

## Hard rules
- NEVER index, read from the agent, or expose through a tool: `data/generated/open_incidents.jsonl`
  (beyond the alert fields) or `data/generated/ground_truth.jsonl`. Only evals may read ground truth.
- Do not use `mcp.server.fastmcp` or other MCP SDK v1 imports. If unsure of a v2 API, say so and
  point to the docs page instead of guessing.
- Do not add LangChain, LangGraph, CrewAI, LlamaIndex or similar frameworks unless the task says so.
  (A LangGraph port is planned only after v1.0.)
- Do not invent metrics or results. Numbers in README/docs come only from `evals/results/*.json`.
- MCP tool errors the model should read are raised as `ToolError`, not protocol errors.
- `create_ticket` writes only to `data/tickets.jsonl`. No tool may touch real systems.
- Secrets come from `.env` (gitignored). Never hard-code keys.

## Conventions
- Small, typed functions. Dataclasses outside the MCP server; pydantic only where the SDK needs it.
- Every log line, chunk and incident has a stable `id`; anything the agent cites must be one of these.
- Tool results are short: truncate long messages, always include ids.
- Prefer clear code over clever code. Add a one-line docstring explaining *why* when it isn't obvious.

## Testing
- Every new function gets a pytest test that runs offline: `ONCALL_EMBEDDER=hash` and `LocalBackend`.
- Never require Elasticsearch, a model download or an LLM API in unit tests; use fakes.
- Commands: `pytest` · `python -m oncall.datagen.generate` · `docker compose up -d` ·
  `python -m oncall.ingest` · `python -m evals.eval_retrieval --backend es`.

## How to help (learning mode)
The owner is new to writing agent code and must be able to explain the core logic. For files listed in
`.github/instructions/tutor-mode.instructions.md`, work comment-first: he outlines each function as
comments, you write code under his comments and explain it; don't restructure or add steps unless he
writes "write it".
For everything else (Docker, configs, CLI wiring, test fixtures, docs), write complete code.
When you review his code: point to the line, explain the problem, suggest the smallest fix.
When a request is ambiguous or conflicts with these rules, ask before writing code.
