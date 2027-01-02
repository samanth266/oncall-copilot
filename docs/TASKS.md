# OnCall Copilot — task list (fast track, ~2.5 weeks)

Goal: a working, measured agentic RAG project on the resume by day 10, finished by day 14.

Owner tags:
- **[ME]** I outline it as comments and must be able to explain every line (Copilot in comment-first mode).
- **[CP]** Copilot may write it; I read every line before committing.
- **[ME+CP]** I outline/write it, then ask Copilot for a review and edge-case tests.

Each task has a "Done when" line. Tick it only when that is true and `pytest` passes.
Design reference: `docs/DESIGN.md`.

---

## Days 1–4 — data and retrieval
- [x] **T1 [ME]** Push this repo to GitHub; venv; `pip install -e ".[dev]"`; `pytest` green; open the folder
  in VS Code and run the Copilot check prompt (see README). Done when: repo on GitHub, tests pass,
  Copilot's summary mentions the ground-truth rule, MCP SDK v2 and comment-first mode.
- [x] **T2 [ME]** Read 1 incident end to end (`logs.jsonl` + `ground_truth.jsonl`), then investigate 1 open
  incident by hand with `python -m oncall.search.cli` and write its report JSON. (30–45 min)
  Done when: steps written in `NOTES.md` — these become the agent's strategy.
- [x] **T3 [ME]** `docker compose up -d`, `python -m oncall.ingest`. Done when: 3 indices have expected counts.
- [x] **T4 [ME]** `eval_retrieval` on ES with MiniLM, both `--query` modes; save JSON.
  Done when: README retrieval table filled from `evals/results/`.
- [x] **T5 [CP]** `oncall/search/rerank.py` (cross-encoder) + `--rerank` flag. Done when: offline test passes.
- [x] **T6 [ME]** Measure hybrid vs. hybrid + re-ranker; look at the misses; write the one-sentence result.
  Done when: "recall@1 went A → B with re-ranking (+N ms/query)" is in NOTES.md. Tag `v0.1-retrieval`.

## Days 5–9 — MCP server and agent
- [x] **T7 [CP]** `oncall/mcp_server.py`, 4 tools, SDK v2, `ToolError` on bad input, in-memory client tests.
  Done when: every tool works in MCP Inspector and tests pass.
- [x] **T8 [ME]** Pick the dev model: one LLM call with the tool definitions, print the tool call it asks for.
  Try 2 models, keep the one that produces valid calls. Done when: choice + reason in NOTES.md.
- [x] **T9 [ME]** Fixed script (no LLM): call the tools in the order from T2 and print results. Done when: skipped: tools already verified through Copilot (D31).
- [x] **T10 [ME]** The agent loop (comment-first): model turn → tool turn → repeat, budget 12, JSONL trace.
  Done when: runs end to end on 1 incident. **Paste agent.py into Claude for review before T11.**
- [x] **T11 [ME+CP]** `oncall/report.py`: report dataclass + `validate_report()` citation rules + tests.
- [ ] **T12 [ME]** Folded into S1 (reflection step); the agent already follows the stages through its prompt.
- [x] **T13 [ME]** Run 5 incidents end to end; read every trace; fix the worst problem.
  Done when: tag `v0.2-agent`. **Add the project to the resume.**

## Days 10–14 — evals and polish
- [x] **T14 [ME+CP]** `evals/eval_agent.py`: root-cause accuracy, cause-service accuracy, evidence precision,
  hallucinated citations, stale-runbook rate, tool calls/tokens. I write the metric functions; [CP] the runner.
- [x] **T14b [ME+CP]** Baseline 3, single-shot RAG with one LLM call (`evals/baseline_llm.py`): give the model
  the alert, the top 5 log lines and the top 5 runbook chunks; it returns a report in the same schema, with no
  tools and no loop. Same model as the agent. Done when: it runs on all 35 open incidents and is scored by the
  same metric functions as the agent.
- [x] **T15 [ME]** Eval, 1 run each (runs 2–3 optional): (1) single-shot retrieval, (2) two-step pipeline,
  (3) single-shot RAG with one LLM call, (4) agent. Done when: one README table with all four; the agent beats the strongest baseline.
- [x] **T16 [ME]** Read 10–20 failed traces, fix the biggest failure category, re-run. Log in `evals/CHANGELOG.md`.
- [x] **T17 [CP]** Dockerfile + compose services (`seed`, `mcp-server`, `agent`, optional `ollama`).
  Done when: `docker compose up -d && docker compose run agent eval` reproduces the README table.
- [x] **T18 [ME]** README: metrics first, architecture diagram, sample report, the error-analysis story,
  limitations. Done when: tag `v1.0`; resume bullet updated with real numbers.

## If time allows (in this order)
- [ ] **S1 [ME]** Query rewriting (`--no-rewrite`) and reflection (`--no-reflect`), measured as ablations.
- [ ] **S2 [CP]** OpenTelemetry spans → Phoenix; one Phoenix screenshot in the README.

## Later (v1.1+, while interviewing)
- Harder eval set: varied alert and incident wording, decoy errors on other services, two overlapping incidents.
- Runs 2–3 for variance; a paid model for comparison (e.g. Gemini Helium).
- Faithfulness LLM judge checked against 20 hand-labelled reports
- GitHub Action: offline retrieval eval on every push
- `get_service_dependencies` tool over a service graph
- Model comparison (2–3 models: accuracy, tool calls, cost)
- LangGraph port of the agent stages + comparison table
- Webhook that accepts an Alertmanager payload and starts an investigation
