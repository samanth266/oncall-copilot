# OnCall Copilot design doc

Last updated Dec 27, 2026 · Samanth Kumar

## Overview

OnCall Copilot takes an alert, investigates it the way an on-call engineer would, and returns a root-cause report in which every claim points to a log line, past incident or runbook section it actually retrieved.

An alert names a symptom ("checkout-api request timeouts"), not a cause. The cause could be a slow query, an exhausted connection pool, GC pauses or an evicted cache. A human narrows it down by searching logs in the alert window, forming a hypothesis, checking similar past incidents and opening the right runbook. OnCall Copilot automates that loop with an LLM that calls search tools over Elasticsearch through an MCP server.

**Example investigation (INC-1087, "checkout-api request timeouts")**

1. The agent searches checkout-api logs from 20 minutes before the alert and finds `timeout calling order-db after 5000ms`.
2. The cause probably lives on order-db, so it searches order-db logs and finds `duration: 18000 ms statement: SELECT * FROM orders WHERE customer_email = $1` and `seq scan on orders rows=31000000`.
3. It searches runbooks for "slow query sequential scan" and gets `db-slow-query-missing-index#diagnosis`.
4. It finds two past incidents with the same cause, both fixed by `CREATE INDEX CONCURRENTLY`.
5. It writes the report: cause = missing index on orders.customer\_email, cause service = order-db, evidence = 3 log ids, runbook = `db-slow-query-missing-index#mitigation`, confidence = high.

**What it shows an interviewer:** agentic RAG (hybrid search with cross-encoder re-ranking, query rewriting, a reflection step), tool use (MCP), a staged agent loop with a stopping rule, grounded citations, evals with real numbers, and end-to-end tracing. It builds directly on SIEM work at OpenText: logs, Elasticsearch, Kafka and root-causing customer issues.

## Goals and non-goals

The project succeeds if the agent beats all three baselines (single-shot retrieval, the two-step pipeline, and single-shot RAG with one LLM call) on root-cause accuracy, measured on 35 held-out incidents, and every number in the README can be reproduced with one command.

**Goals**

- Find the correct root-cause category (runbook id) for held-out incidents, and beat every baseline, including one that has an LLM but no investigation loop.
- Cite evidence: every claim links to a log id or runbook chunk the tools returned. No invented evidence.
- Run locally for free: Docker Compose, a free or local model, no paid services required.
- Be explainable: the agent loop, fusion and metrics are hand-written, small and readable.
- Make each agentic technique measurable: re-ranking, query rewriting and reflection each get an on/off comparison in the eval.

**Non-goals**

- No automatic remediation. `create_ticket` writes to a local file; nothing touches real systems.
- No production log volumes. About 20k synthetic lines is enough to test the ideas.
- No metrics or traces as input data in v1; logs, incidents and runbooks only.
- No multi-agent setup unless error analysis shows one agent can’t do the job. v1 uses a hand-written loop; a LangGraph port comes after v1.0, as a comparison.

## Architecture

The agent never queries Elasticsearch directly: every read goes through an MCP tool, so the same tools work with any MCP client, and every piece of evidence has an id the agent can cite.

```mermaid
flowchart TD
    LLM["LLM (swappable)<br/>local or API model"]
    A["Open incident<br/>alert title, service, time"] --> AG["Agent loop<br/>plan → investigate → verify → report<br/>max 12 tool calls"]
    LLM <-->|messages and tool calls| AG
    AG --> R["Root-cause report<br/>cause + cited evidence"]
    AG -->|MCP client| M["MCP server<br/>search_logs · search_runbooks<br/>find_similar_incidents · create_ticket"]
    M --> T["tickets.jsonl<br/>local file only"]
    M --> S["Search layer<br/>BM25 + kNN, RRF, cross-encoder re-rank"]
    G["Data generator + ingest<br/>offline, once"] --> ES
    S --> ES
    subgraph ES["Elasticsearch"]
        L["oncall-logs<br/>BM25 only"]
        I["oncall-incidents<br/>hybrid"]
        RB["oncall-runbooks<br/>hybrid"]
    end
```

The eval harness sits outside this picture. It reads the agent's report and compares it to `ground_truth.jsonl`, which nothing in the diagram can reach.

## Data model

Three Elasticsearch indices hold what the agent may search. The held-out incidents and their answers live in files that are never indexed, so the agent can't see them.

| Data | Where | Size | Agent can see? | Key fields |
| --- | --- | --- | --- | --- |
| Logs | `oncall-logs` | \~20k lines | Yes | `@timestamp`, `service`, `host`, `level`, `message`, `trace_id`, `id` |
| Past incidents | `oncall-incidents` | 85 | Yes | `title`, `service`, `alert_at`, `root_cause`, `resolution`, `runbook_id`, `embedding` |
| Runbook chunks | `oncall-runbooks` | 18 runbooks, \~90 chunks | Yes | `runbook_id`, `section`, `text`, `services`, `tags`, `status`, `last_reviewed`, `embedding` |
| Open incidents | `open_incidents.jsonl` | 35 | Alert only | `id`, `title`, `service`, `alert_at`, `severity` |
| Ground truth | `ground_truth.jsonl` | 35 | Never | `runbook_id`, `cause_service`, `root_cause`, `signal_log_ids` |

**How the synthetic data stays realistic**

- 16 failure scenarios, each mapped to one current runbook.
- Alert titles describe symptoms. Several scenarios share the same alerts, such as "p99 latency high".
- Evidence often sits on a different service from the alert (cause on order-db, alert on checkout-api).
- About 90% of lines are noise, including harmless WARNs that look alarming.
- 2 deprecated runbooks compete with current ones in search.
- The latest third of each scenario's incidents is held out, as if they happened after everything indexed.

## Retrieval design

Runbooks and past incidents use hybrid search (BM25 plus kNN, merged with RRF), then a cross-encoder re-ranks the top results. Logs use BM25 with filters only, because exact tokens like `EAI_AGAIN` matter most there.

| Decision | Choice | Why |
| --- | --- | --- |
| Keyword search | Elasticsearch BM25 on `search_text` | Exact error codes, hostnames and class names |
| Vector search | `dense_vector` (384 dims, cosine) + kNN, `num_candidates` = max(100, 4k) | Paraphrases ("pods keep restarting" vs. "CrashLoopBackOff") |
| Embedding model | `all-MiniLM-L6-v2`, runs on CPU | Free, fast, good enough to start. Try `bge-small-en-v1.5` later. |
| Fusion | Reciprocal Rank Fusion in Python, k = 60, 50 candidates per side | Rank-based, so it doesn't need score calibration; about 10 lines you can explain |
| Runbook chunking | One chunk per `##` section, prefixed with the runbook title | Citable as `runbook-id#section`; each chunk makes sense alone |
| Incident text | title + root cause + resolution | What a similar-incident search should match |
| Filters | service, level, time window, exclude `status: deprecated` | Narrow search the way an engineer would |
| Re-ranking | Cross-encoder (bge-reranker-base, CPU) re-scores the top 30 hybrid results and keeps the top 5 | Reads query and chunk together, so it ranks more precisely than embeddings alone. Fixes the right runbook sitting at rank 2–5. |

**Interface:** the MCP tools call one search layer, `keyword()`, `vector()` and `hybrid()` with a `Filters` object. It has two backends: `ESBackend` (the real one) and `LocalBackend` (in-memory, for tests and CI).

Re-ranking is a separate `rerank()` step after `hybrid()`, behind a flag, so the eval can report hybrid with and without it: recall@1, MRR and added latency per query.

## MCP server

The MCP server exposes 4 tools that wrap the Week 1 search layer. It runs over stdio locally and Streamable HTTP in Docker, and uses the MCP Python SDK v2 (spec 2026-07-28).

| Tool | Inputs | Returns | Notes |
| --- | --- | --- | --- |
| `search_logs` | `start`, `end` (ISO), `query?`, `service?`, `levels?`, `k=20` (max 50) | `[{id, timestamp, service, level, message}]` | BM25 only when a query is supplied; empty query lists WARN/ERROR lines (or the requested levels) by time. Time window required, max 2 h, so the agent can't fetch everything. |
| `search_runbooks` | `query`, `k=5`, `include_deprecated=false` | `[{chunk_id, runbook_id, title, section, status, last_reviewed, text}]` | Hybrid search. Deprecated runbooks hidden unless asked for. |
| `find_similar_incidents` | `query`, `k=5`, `service?` | `[{id, title, service, root_cause, resolution, runbook_id}]` | Hybrid search over resolved incidents only. |
| `create_ticket` | `title`, `summary`, `severity`, `evidence_ids` | `{ticket_id}` | Appends to `data/tickets.jsonl`. The only tool with side effects. |

**Tool design rules**

- Descriptions are written for the model: what the tool is for, when to use it, and one example query.
- Results are short. Truncate long messages and return ids the agent can cite.
- Errors come back as tool results the model can read (`ToolError`), such as "window too large, max 2h". They are not protocol errors.
- Test every tool with the MCP Inspector and an in-memory client test before any LLM uses it.

## Agent loop

The agent is a hand-written loop of about 200 lines that moves through four stages (plan, investigate, verify, report): the model picks a tool, the code runs it through the MCP client, and the loop repeats until the model submits a report or hits the 12-call budget.

1. **Start:** a system prompt plus the open incident (title, service, `alert_at`, severity).
2. **Model turn:** the model returns either tool calls or a final `submit_report` call.
3. **Tool turn:** the code validates the arguments, calls the MCP tool, truncates the result, appends it to the message history and records the step in the trace.
4. **Repeat** until `submit_report` is called, 12 tool calls are used, or 3 tool errors happen in a row.
5. **Budget hit:** force one last turn with only `submit_report` available and `confidence: low`.
6. **Validate:** check the report against its schema and the citation rules. If it fails, give the model one retry with the error message.

**Stages** (the current stage is kept in the agent’s state and recorded on every trace span)

| Stage | What happens | Ends when |
| --- | --- | --- |
| Plan | The model states 2–3 hypotheses from the alert and picks the first log search | Hypotheses written |
| Investigate | Tool calls. Before each runbook or incident search, the model rewrites raw evidence into a clean query (query rewriting) | The model believes it has enough evidence, or the budget runs low |
| Verify | One reflection turn: does every claim have cited evidence, and was each competing hypothesis ruled out? If not, go back to Investigate once | Checks pass, or the one extra round is used |
| Report | `submit_report`, then schema and citation validation | Report valid, or one retry used |

**Query rewriting example:** evidence `seq scan on orders rows=31000000` becomes the runbook query “slow query sequential scan missing index”. Raw log lines are noisy queries; rewritten ones match runbook language.

**Measured, not assumed:** `--no-rewrite` and `--no-reflect` flags turn each technique off, so the eval reports what each one adds to accuracy and costs in tool calls.

**System prompt strategy** (an investigation method, not a script)

- Start with the alerting service's WARN/ERROR logs in a window from 30 minutes before the alert to 15 minutes after.
- State a hypothesis, then look for evidence for and against it. If the logs blame another service, search that service.
- Ignore lines that also appear well before the incident started; they're background noise.
- Check similar past incidents and the matching runbook before concluding.
- Prefer current runbooks over deprecated ones, and say so if only a deprecated one fits.

**Model choice:** the model is a config setting (`ONCALL_MODEL`). Use a free model during development, and compare 2–3 models in the final eval. One thin adapter per provider converts tool schemas and responses.

**Framework:** v1 is hand-written, so every part can be explained. After v1.0, the same four stages are ported to a LangGraph `StateGraph` (one node per stage, the verify-to-investigate loop as a conditional edge) and both versions run the same eval. LangGraph is the layer to learn: LangChain 1.0’s `create_agent` runs on LangGraph underneath, and LangChain’s integrations are only needed where they save code.

## Report schema and citation rules

The agent's output is structured JSON, so it can be graded automatically: the category and service fields are checked against ground truth, and the evidence ids against the signal lines.

```json
{
  "incident_id": "INC-1087",
  "root_cause_category": "db-slow-query-missing-index",
  "cause_service": "order-db",
  "summary": "Queries on orders filtered by customer_email had no index; sequential scans over 31M rows saturated order-db CPU.",
  "evidence": [
    {"log_id": "a1b2c3d4e5f60718", "why": "18s query on orders by customer_email"},
    {"log_id": "0f9e8d7c6b5a4321", "why": "seq scan on orders, 31M rows"}
  ],
  "runbook": "db-slow-query-missing-index#mitigation",
  "similar_incidents": ["INC-1012", "INC-1044"],
  "confidence": "high",
  "next_steps": ["CREATE INDEX CONCURRENTLY on orders(customer_email)"]
}
```

**Citation rules (enforced in code, not just in the prompt)**

- `root_cause_category` must be an existing runbook id.
- Every `log_id`, `runbook` and `similar_incidents` entry must appear in a tool result from this run. Unknown ids are removed and counted as hallucinated citations.
- At least one log line must be cited, or confidence is forced to `low`.
- A deprecated runbook can't be the `runbook` value unless no current one was returned.

## Evaluation plan

Every headline metric except faithfulness is checked in code against ground truth. Faithfulness uses an LLM judge that is validated against hand labels before its numbers are trusted. Each change is measured against the same 35 held-out incidents.

| Metric | Computed as | Target |
| --- | --- | --- |
| Root-cause accuracy | `root_cause_category` == ground-truth `runbook_id` | Beat the strongest baseline by 10+ points |
| Cause-service accuracy | `cause_service` == ground truth | Report it |
| Evidence precision | Cited log ids that are in `signal_log_ids` / all cited log ids | ≥ 0.8 |
| Hallucinated citations | Cited ids that no tool returned this run | 0 |
| Stale-runbook rate | Reports that cite a deprecated runbook | Near 0 after the fix |
| Cost | Tool calls, tokens, seconds per incident (median) | Report it |
| Faithfulness | LLM judge: share of summary claims supported by the cited evidence. Checked first against 20 reports you label by hand | ≥ 0.9, judge agrees with your labels ≥ 85% |

**Baselines, all in one table:** (1) single-shot hybrid retrieval on the alert title (top runbook = answer, no LLM), (2) the fixed two-step pipeline, top 5 log lines added to the query (no LLM; `title+logs`), (3) single-shot RAG with one LLM call: the model gets the alert, the top 5 log lines and the top 5 runbook chunks and picks the cause, with no tools and no loop, (4) the agent. Baseline 3 shows whether the gain comes from investigating or just from having an LLM. Run (3) and (4) with the same model. Measured so far (T4, hybrid, MiniLM): baseline 1 recall@1 = 0.257, baseline 2 = 0.486.

**Error analysis loop:** run the eval, read every failed trace, put each in one category (for example: stopped too early, never searched the cause service, trusted a red-herring WARN, chose a deprecated runbook), fix the biggest category, then run again. Keep a short log of each round in `evals/CHANGELOG.md`; it becomes the README story.

**Variance:** LLM runs aren't deterministic. Run the agent eval 3 times per configuration and report the mean and the range.

**Ablations:** one table with the full agent, then each technique turned off: no re-ranker, no query rewriting, no reflection. This shows what each part adds.

**CI regression check:** a GitHub Action runs the retrieval eval on every push (LocalBackend, offline) and fails if runbook recall@5 drops more than 3 points below the saved baseline.

## Observability and deployment

Every agent run writes one JSONL trace file, and the whole system starts with `docker compose up`.

**Trace (one line per step in `traces/<incident>-<timestamp>.jsonl`)**

- `step`, `type` (model\_call or tool\_call), `model`, `tool`, `args`, `result_ids`, `latency_ms`, `input_tokens`, `output_tokens`, `error`
- The final line holds the report and the validation results. Retrieval steps also record the query, filters, and top-k ids with scores before and after re-ranking, so you can tell a retrieval miss from a reasoning mistake.
- `python -m oncall.trace show <file>` prints a readable timeline. This is the main tool for error analysis.
- Required: emit the same steps as OpenTelemetry spans with GenAI attributes and send them to Arize Phoenix (open source, runs in Docker). One trace per investigation, with a span per stage, LLM call and tool call.

**Docker Compose services**

| Service | Image | Purpose |
| --- | --- | --- |
| `elasticsearch` | elastic 9.x | Indices |
| `seed` | project image | Generates data and runs ingest once, then exits |
| `mcp-server` | project image | Tools over Streamable HTTP |
| `agent` | project image | `investigate` and `eval` commands |
| `ollama` (optional profile) | ollama | Local model |
| phoenix | arize-phoenix | Trace viewer for every investigation |

API keys come from `.env`, which is listed in `.gitignore`. A reviewer runs `docker compose up -d && docker compose run agent eval` and gets the README table.

## Milestones

Fast track: about 14 working days, with a git tag and a working demo at the end of each phase, so the project is presentable even if a later phase slips. Query rewriting, reflection and Phoenix tracing come next if time allows; the faithfulness judge, CI check, model comparison and LangGraph port are planned for v1.1+. Task-level detail is in `docs/TASKS.md`.

```mermaid
flowchart LR
    W1["Days 1–4<br/>Data + retrieval<br/>ES, hybrid search, re-ranker, retrieval eval"] --> G1{{"v0.1-retrieval"}}
    G1 --> W2["Days 5–9<br/>MCP server + agent<br/>loop, report validation, traces"] --> G2{{"v0.2-agent<br/>add to resume"}}
    G2 --> W3["Days 10–14<br/>Evals + polish<br/>agent eval vs baselines, Docker, README"] --> G3{{"v1.0"}}
```



After v1.0 (optional, about 3 days): port the agent to LangGraph and add a comparison table to the README.

## Risks and open questions

The biggest risk is a small local model producing malformed tool calls. Test that in the first two days of Week 2, before building more on top of it.

| Risk | Impact | Mitigation |
| --- | --- | --- |
| Local model produces malformed tool calls | Agent eval numbers become meaningless | Test 2–3 models on 5 incidents first; validate arguments and retry once |
| Free-tier rate limits during evals | 35 incidents × 3 runs doesn't finish | Cache tool results; slow down requests; keep one paid fallback |
| Synthetic data is too easy or too regular | High scores that don't impress | Add harder scenarios: two overlapping failures, misleading noise, a cause outside the time window |
| Scope creep (UI, more tools, frameworks) | Week 3 slips | Only add something if an eval failure category calls for it |
| MCP SDK v2 API differs from older tutorials | Time lost on outdated examples | Use the official v2 docs and their test examples only |
| LLM judge disagrees with human judgment | Faithfulness numbers can’t be trusted | Label 20 reports by hand first, report the judge’s agreement rate, and fix the judge prompt until it reaches 85% |

**Open questions**

- Should the agent also see a list of recent deploys (a `recent_changes` tool)? Several scenarios are release-triggered.
- Which re-ranker gives the better accuracy-latency trade-off here: bge-reranker-base or bge-reranker-v2-m3?
- Which 3 models go in the final comparison?

## Copilot prompts

Copilot generates the boilerplate. For the core parts (agent loop, fusion, metrics), you write the code yourself and use Copilot to review, explain and test it. Attach the relevant files to each prompt with `#file` and give it one task at a time.

**Setup: repository instructions** (save as `.github/copilot-instructions.md`, which Copilot Chat reads automatically)

```markdown
Project: OnCall Copilot, an incident-triage agent over logs, past incidents and runbooks.
Stack: Python 3.11+, Elasticsearch 9.x (elasticsearch-py 9), sentence-transformers, MCP Python SDK v2 (spec 2026-07-28), pytest.
Rules:
- Keep functions small and typed. Use dataclasses, not pydantic, outside the MCP server.
- Do not add frameworks (LangChain, LangGraph, CrewAI) unless asked.
- Do not use `mcp.server.fastmcp` imports; they are SDK v1.
- Never index data/generated/open_incidents.jsonl or ground_truth.jsonl.
- Every new function gets a pytest test that runs offline (ONCALL_EMBEDDER=hash, LocalBackend).
```

**Week 1: data and retrieval**

```text
#file:oncall/datagen/scenarios.py #file:data/runbooks/kafka-consumer-lag.md
Add a new Scenario "kafka-poison-message": a consumer is stuck retrying one malformed record forever (deserialization exception, same offset repeated, lag on one partition only). Follow the existing scenarios' design rules in the module docstring. Then write the matching runbook in the same format as kafka-consumer-lag.md.
```

```text
#file:oncall/search/es_backend.py
Explain, line by line, what the kNN query sends to Elasticsearch, what num_candidates does per shard, and what happens when a filter is combined with kNN. Don't change the code.
```

```text
#file:evals/eval_retrieval.py #file:oncall/search/fusion.py
Add a --rrf-weights option (e.g. "1.5,1.0") that passes weights to rrf() for the hybrid mode, and a test showing that a higher keyword weight moves a keyword-only hit up.
```

```text
#file:oncall/search/base.py #file:evals/eval_retrieval.py
Add oncall/search/rerank.py with a CrossEncoderReranker (sentence-transformers CrossEncoder, model BAAI/bge-reranker-base) that takes a query and a list of Hits and returns them re-sorted with the cross-encoder score. Add a --rerank flag to eval_retrieval.py that re-ranks the top 30 hybrid hits, and print median added latency per query. Tests must run offline with a fake reranker.
```

**Week 2: MCP server and agent**

```text
#file:oncall/search/base.py #file:oncall/search/factory.py
Create oncall/mcp_server.py with the MCP Python SDK v2 (check the official docs, not v1 examples). Expose 4 tools: search_logs, search_runbooks, find_similar_incidents, create_ticket, with the inputs and outputs in docs/DESIGN.md "MCP server". Raise ToolError for bad input (e.g. time window > 2h). Add tests that call each tool through the SDK's in-memory client.
```

```text
#file:oncall/agent.py
I wrote this agent loop by hand. Review it, but don't rewrite it. List bugs and edge cases: malformed tool arguments, the model calling a tool that doesn't exist, empty results, the budget running out, the message history growing too large. For each, point to the line and suggest the smallest fix.
```

```text
#file:oncall/agent.py
Write oncall/report.py: a dataclass for the report schema in docs/DESIGN.md, plus validate_report(report, seen_ids) that enforces the citation rules and returns a list of violations. Include pytest tests for each rule.
```

```text
#file:oncall/agent.py
I wrote the plan/investigate/verify/report stages myself. Don't change the logic. Add OpenTelemetry tracing: one root span per investigation, a child span per stage, LLM call and tool call, with GenAI semantic-convention attributes (model, token counts) plus oncall.stage, oncall.tool, oncall.result_ids. Export over OTLP to the phoenix service in docker-compose.yml. Keep the existing JSONL trace.
```

**Week 3: evals and polish**

```text
#file:evals/eval_retrieval.py #file:oncall/report.py
Create evals/eval_agent.py that runs the agent on every open incident N times (--runs 3), compares each report to ground_truth.jsonl, and prints root-cause accuracy, cause-service accuracy, evidence precision, hallucinated citations, stale-runbook rate, and median tool calls/tokens/seconds, as mean and min–max across runs. Save the JSON to evals/results/.
```

```text
#file:traces/INC-1087-20261222T1405.jsonl
This agent run got the wrong root cause. Summarize the investigation step by step, then tell me where the reasoning went wrong and which failure category it belongs to: stopped early, wrong service, red herring, stale runbook, other.
```

```text
#file:docker-compose.yml #file:pyproject.toml
Add a Dockerfile and extend docker-compose.yml with seed, mcp-server and agent services as described in docs/DESIGN.md "Observability and deployment". The seed service generates data and ingests, then exits. Read secrets from .env.
```