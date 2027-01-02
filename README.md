# OnCall Copilot

An agent that investigates why a service is failing. Given an alert, it searches logs, past incidents and runbooks, then writes a root-cause report that cites its evidence.

## Results

| Retrieval, 35 held-out incidents (hybrid search, MiniLM) | Alert title only | Title + top 5 log lines |
|---|---|---|
| Runbook recall@1 | 0.257 | 0.486 |
| Runbook recall@5 | 0.771 | 0.686 |
| Runbook MRR | 0.475 | 0.600 |
| Deprecated runbook ranked above correct | 0.286 | 0.229 |
| Similar-incident hit@1 | 0.743 | 0.686 |

Adding log evidence nearly doubles first-place accuracy, but a fixed pipeline also pulls in red-herring log lines, which cause most of the remaining misses. That gap is what the agent has to close.

| Runbook recall@1 with cross-encoder re-ranking (ms-marco-MiniLM, top 40) | 0.371 | 0.314 |

Re-ranking helps short queries (+11 pts) but hurts long log-laden ones (−17 pts), at ~0.5 s per query on CPU.

Cross-encoder re-ranking (ms-marco-MiniLM-L-6-v2, top 40 candidates): title only recall@1 0.257 → 0.371;
with log lines it lowers recall@1 (0.486 → 0.31–0.37) but raises recall@5 (0.686 → 0.829), at ~0.5–1.5 s per
query on CPU. It helps short, evidence-based queries, which is what the agent's query rewriting produces.

| Agent, early check (4 held-out incidents, Gemini 3.5 Flash Lite) | Result |
|---|---|
| Correct root-cause runbook | 4/4 (INC-1053, 1087, 1079, 1097) |
| Correct cause service | 4/4 (incl. INC-1087, where the cause is on order-db, not the alerting checkout-api) |
| Cited evidence that is a real signal line | 9/9 |
| Similar incidents with the same cause | 12/12 |
| Tool calls per investigation | 4–6 |
| Input tokens per investigation | 12k–27k |

Three of these four incidents were misses for the fixed retrieval pipelines (right runbook at rank 8–9).
Full eval over all 35 incidents, 3 runs each, against 3 baselines: Week 3.

## Architecture

```
alert ──► agent loop (week 2) ──► MCP tools ──► search layer (week 1) ──► Elasticsearch
                                   search_logs         BM25 + kNN + RRF       oncall-logs
                                   find_similar_incidents                     oncall-incidents
                                   search_runbooks                            oncall-runbooks
                                   create_ticket
```

## Docs

- [`docs/DESIGN.md`](docs/DESIGN.md): architecture, retrieval, MCP tools, agent loop, evals, Copilot prompts
- [`docs/TASKS.md`](docs/TASKS.md): the task list, with who writes what
- [`.github/copilot-instructions.md`](.github/copilot-instructions.md): project context GitHub Copilot reads automatically

## Quick start

Windows (PowerShell):

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1      # if blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
pip install -e ".[dev]"
python -m oncall.datagen.generate
pytest
```

macOS / Linux:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

python -m oncall.datagen.generate          # synthetic logs + incidents -> data/generated/
pytest                                     # offline unit tests

docker compose up -d                       # Elasticsearch on :9200 (add --profile ui for Kibana)
python -m oncall.ingest                    # embed + index runbooks, incidents, logs
python -m evals.eval_retrieval --backend es --out evals/results/es-minilm-title.json
python -m evals.eval_retrieval --backend es --query title+logs --out evals/results/es-minilm-title-logs.json

python -m oncall.search.cli runbooks "index went read only after the disk filled" --backend es
```

No Docker? `--backend local` runs the same search logic in memory. `ONCALL_EMBEDDER=hash` skips the model download (lexical only, for tests).

## The dataset, and why it's built this way

* **16 failure scenarios**, each mapped to one current runbook (`oncall/datagen/scenarios.py`). Examples: Kafka consumer lag, Elasticsearch flood-stage watermark, Hikari pool exhaustion, expired TLS cert, DNS failures, bad deploy config.
* **Alerts describe symptoms, not causes.** `checkout-api request timeouts` could be a connection pool, a slow query, or GC. The agent has to look at logs to tell them apart.
* **Evidence often lives on another service.** A slow query alerts on checkout-api, but the proof is in order-db logs.
* **Noise and red herrings.** About 90% of log lines are normal traffic, including scary-looking WARNs that don't matter.
* **2 deprecated runbooks** (`status: deprecated`, old `last_reviewed`). They compete with current ones in search on purpose, which gives you a real failure mode to find and fix.
* **Held-out split.** The latest third of incidents per scenario is "open": the agent only sees the alert. Answers sit in `ground_truth.jsonl`, which is never indexed.

## Layout

```
oncall/datagen/     scenarios + generator
oncall/runbooks.py  markdown -> section chunks (citable as runbook-id#section)
oncall/embed.py     MiniLM embedder (+ offline hash stand-in)
oncall/search/      fusion (RRF), local backend, Elasticsearch backend, CLI
oncall/ingest.py    load everything into Elasticsearch
evals/              retrieval eval (week 1); agent eval goes here in week 3
data/runbooks/      18 runbooks (16 current, 2 deprecated)
```

## Working with GitHub Copilot

Open this folder itself in VS Code (File → Open Folder), so Copilot finds `.github/`. Then send this in Copilot Chat to check it loaded the project context:

```text
#file:docs/DESIGN.md #file:docs/TASKS.md
Before we write any code: in 5–6 bullets, summarize what this project does, the architecture from alert to report, which files use comment-first mode, and the hard rules you'll follow. Then tell me which task in TASKS.md is the first one tagged [CP]. Don't write code yet.
```

The answer should mention that ground truth is never exposed to the agent, MCP SDK v2 only, and comment-first mode. Then work through `docs/TASKS.md` in order.

## Use the tools from VS Code Copilot

The MCP server works with any MCP client. With Elasticsearch running, open `.vscode/mcp.json`, start the
`oncall` server, and in Copilot Chat's agent mode ask it to investigate an alert. In testing, Copilot
investigated INC-1053 through these tools and found the same cause, runbook and evidence ids as the agent.
