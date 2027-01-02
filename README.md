# OnCall Copilot

An agent that investigates why a service is failing. Given an alert, it searches logs, past incidents and runbooks, then writes a root-cause report that cites its evidence.

## Results

Evaluated on 35 held-out incidents (the latest third of each failure scenario; answers never indexed or shown
to the agent). Model: Gemini 3.5 Flash Lite (free tier). 1 run per configuration.

| Approach | Root cause | Cause service | Evidence precision | Invented ids / report | Median cost per incident |
|---|---|---|---|---|---|
| Single-shot retrieval (alert title → top runbook) | 25.7% | — | — | 0 | 0.2 s |
| Two-step pipeline (title + top 5 log lines → top runbook) | 48.6% | — | — | 0 | 0.2 s |
| Single-call RAG (one LLM call with those lines, runbooks, incidents) | 77.1% | 77.1% | 45.7% | 0.60 | 1 call · 1.9k tokens · 6 s |
| **Agent** (tools in a loop, MCP) | **100%** | **97.1%** | **100%** | **0** | 4 tool calls · 12.5k tokens · 24 s |
| Agent without past-incident lookup (ablation) | 100% | 97.1% | 100% | 0.31, all caught | 5 tool calls · 15.7k tokens · 22 s |

**What the numbers show**
- **Investigating beats a single LLM call.** With the same model, one call with pre-selected context reaches
  77% on root cause but only 46% evidence precision: the top log lines it's given are mostly noise. The agent
  follows clues to the service where the cause is (e.g. checkout-api timeouts → order-db slow queries).
- **Accuracy comes from the investigation, not from copying past incidents.** Hiding `find_similar_incidents`
  left accuracy unchanged; it only cost one extra tool call and ~25% more tokens.
- **Citation checking matters.** Single-call RAG invented log ids even when shown the real ones (0.6 per report).
  Without the similar-incidents tool, the agent invented incident ids such as INC-9999 to fill that field; every
  one was caught by `validate_report` and removed.
- **Re-ranking depends on the query.** A cross-encoder raised recall@1 for short queries (0.257 → 0.371) but
  lowered it for long, noisy ones (0.486 → 0.314), while raising recall@5 (0.686 → 0.829).

## Reproduce the evaluation

```bash
docker compose up -d elasticsearch && docker compose run --rm seed
python -m evals.eval_retrieval --backend es --query title+logs
python -m evals.eval_agent --runs 1          # resumable; re-run the same command to continue
```

Results are written to `evals/results/agent_eval_<model>.jsonl` (one row per incident and config) and a summary JSON.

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

## Run with Docker

Build the image, start Elasticsearch, then generate and index the dataset:

```bash
docker compose up -d elasticsearch && docker compose run --rm seed
```

Set `ONCALL_MODEL`, `ONCALL_LLM_BASE_URL`, and `ONCALL_LLM_API_KEY` in `.env`, then run an investigation:

```bash
docker compose run --rm agent python -m oncall.agent INC-1053
```

The agent container uses the `tools` profile and does not start with the default Compose services.
Its evaluation runner can also be invoked with `docker compose run --rm agent python -m evals.eval_agent`.
The generated dataset, traces, and evaluation results persist in shared Docker volumes.

## The dataset, and why it's built this way

* **16 failure scenarios**, each mapped to one current runbook (`oncall/datagen/scenarios.py`). Examples: Kafka consumer lag, Elasticsearch flood-stage watermark, Hikari pool exhaustion, expired TLS cert, DNS failures, bad deploy config.
* **Alerts describe symptoms, not causes.** `checkout-api request timeouts` could be a connection pool, a slow query, or GC. The agent has to look at logs to tell them apart.
* **Evidence often lives on another service.** A slow query alerts on checkout-api, but the proof is in order-db logs.
* **Noise and red herrings.** About 90% of log lines are normal traffic, including scary-looking WARNs that don't matter.
* **2 deprecated runbooks** (`status: deprecated`, old `last_reviewed`). They compete with current ones in search on purpose, which gives you a real failure mode to find and fix.
* **Held-out split.** The latest third of incidents per scenario is "open": the agent only sees the alert. Answers sit in `ground_truth.jsonl`, which is never indexed.

## Limitations

- **Synthetic data.** Logs, incidents and runbooks are generated (16 scenarios). Cause lines are distinctive and
  alert titles are templated, so the agent saturates at 100% and this set can't separate stronger agent designs.
  A harder set (varied wording, decoy errors on other services, overlapping incidents) is the next step.
- **One model, one run.** Results are for Gemini 3.5 Flash Lite, 1 run per configuration; LLM runs vary.
- **35 test incidents.** Each incident is ~3 percentage points; differences under ~6 points may be noise.
- **The one remaining cause-service miss** is a definition edge case (an external provider vs. the service
  whose logs show the problem), not a wrong root cause.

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
