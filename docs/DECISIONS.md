# Design decisions

One entry per decision: what I chose, what I rejected, why, and what it costs.
Status: **Accepted** (in the code or plan), **Proposed** (agreed direction, not built yet), **Open** (still deciding).

---

## Data

### D1. Synthetic incidents instead of a public log dataset — Accepted
- **Chose:** a generator with 16 failure scenarios, each mapped to one runbook.
- **Rejected:** public log datasets (e.g. Loghub).
- **Why:** public datasets have no labelled root causes or runbooks, so I couldn't measure accuracy. With a generator, every incident has ground truth.
- **Trade-off:** the data is more regular than real logs (templated alert titles, near-identical past incidents). Listed as a limitation in the README.

### D2. Alerts describe symptoms, not causes — Accepted
- **Chose:** alert titles like "search-svc 429 responses spiking"; several scenarios share the same alerts.
- **Why:** real alerts fire on symptoms. If the alert named the cause, retrieval on the title alone would solve it and there'd be nothing for an agent to do.

### D3. Evidence often lives on a different service than the alert — Accepted
- **Example:** INC-1053 alerts on search-svc, but the cause (thread-pool rejections) is in es-cluster logs.
- **Why:** following dependencies across services is what makes triage hard, and it's what multi-step investigation is for.

### D4. Noise, red herrings and deprecated runbooks on purpose — Accepted
- About 90% of log lines are normal traffic, including harmless warnings (e.g. `deprecated config key 'legacy.timeout'`, which matched the word "timeout" in my T2 search).
- 2 deprecated runbooks compete with current ones in search.
- **Why:** an eval on clean data overstates accuracy. These create real failure modes to find and fix.

### D5. Held-out split by time — Accepted
- **Chose:** the latest third of each scenario's incidents is "open" (alert only); answers are in `ground_truth.jsonl`, which is never indexed or exposed to the agent.
- **Rejected:** a random split.
- **Why:** in real life you only have past incidents when a new one arrives. A random split would let the agent "see the future".

### D6. Identity fields stay fixed within an incident — Accepted
- **Chose:** node names, hosts, topics etc. are fixed per incident; only measurements (latency, counts) vary line to line.
- **Why:** found during T2 — the generator re-randomized every value per line, so INC-1053's logs named es-data-1/2/5 while ground truth said es-data-3. Fixed, with a regression test.

---

## Retrieval

### D7. Elasticsearch for all three stores — Accepted
- **Rejected:** a separate vector database (Chroma, Pinecone) plus a log store.
- **Why:** one system handles BM25, kNN vectors, filters and time ranges. Logs already live in Elasticsearch in most companies, and I know it from SIEM work at OpenText.
- **Trade-off:** heavier to run locally than an embedded vector DB.

### D8. Hybrid search (BM25 + kNN) for runbooks and past incidents — Accepted
- **Why:** BM25 wins on exact tokens (`es_rejected_execution_exception`, `EAI_AGAIN`); vectors win on paraphrases ("pods keep restarting" vs. "CrashLoopBackOff"). Neither alone covers both.

### D9. RRF instead of a weighted score sum — Accepted
- **Why:** BM25 scores are unbounded and cosine similarity is 0–1, so adding them needs normalization and tuning. RRF uses only each document's rank: score = sum of 1/(k + rank), k = 60.
- **Trade-off:** ignores how far ahead a result is. A weighted sum could be more accurate once tuned.
- **Note:** RRF scores are small (max 2/61 ≈ 0.033 with two lists). ~0.03 means "near the top of both lists", not "3% relevant".

### D10. Logs are keyword-only (no embeddings) — Accepted
- **Why:** exact tokens (error codes, hostnames, class names) matter most in logs, and embedding ~20k lines adds cost for little gain.

### D11. Chunk runbooks by section — Accepted
- **Chose:** one chunk per `##` section (Symptoms, Diagnosis, Mitigation, Escalate), prefixed with the runbook title.
- **Rejected:** fixed-size chunks.
- **Why:** each chunk means something on its own, and the agent can cite `runbook-id#mitigation`.
- **Found in T2:** the top 3 results were all sections of one runbook, and Mitigation wasn't among them → see D19.

### D12. all-MiniLM-L6-v2 for embeddings — Accepted
- **Why:** free, runs on CPU, 384 dimensions, good enough to start. Try `bge-small-en-v1.5` if vocabulary mismatch shows up in error analysis.

### D13. Cross-encoder re-ranking — Accepted with conditions
- Measured (T6): title-only recall@1 0.257 → 0.371; title+logs recall@1 0.486 → 0.314; ~470–620 ms per query on CPU.
- Why it hurts long queries: the cross-encoder scores against the whole noisy query (red-herring log lines) and was trained on web Q&A, not log text; re-ranking also discards the exact-match strength of BM25.
- Decision: keep it as an option; use it only on short, rewritten queries (as the agent will produce). Re-test inside the agent.

---

## Tools and agent

### D14. Log search needs a time window and level filter — Accepted
- **Why:** found during T2 — without a window, a search covers 90 days of unrelated incidents. Added `--around`, `--before/--after` and `--level` to the CLI; the agent's `search_logs` tool requires a window (max 2 h).

### D15. `search_logs` can list errors without a query — Proposed
- **Why:** found during T2 — keyword search forces you to guess words. My first query ("429 rejected error") on search-svc returned nothing, because the alerting service logs downstream symptoms, not the cause. An engineer starts by listing all WARN/ERROR lines in the window; the agent should be able to do the same.

### D16. Tools exposed through an MCP server — Proposed (T7)
- **Rejected:** plain Python functions called directly by the agent.
- **Why:** MCP is the standard way to give agents tools. The same server works with any MCP client (IDEs, other agents), and it separates tool code from agent code, so each can be tested alone.

### D17. Hand-written agent loop for v1; LangGraph later — Accepted
- **Rejected for v1:** LangGraph, LangChain, CrewAI.
- **Why:** I need to understand and explain every part of the loop. After v1.0, port the same stages to a LangGraph `StateGraph` and compare on the same eval.

### D18. One agent, not multi-agent — Accepted
- **Why:** one agent with good tools fits a problem this size and is easier to debug. Add more agents only if error analysis shows one agent can't do the job.

### D19. Search runbooks by section and group by runbook — Open
- **Problem (T2):** top 3 chunks were all from one runbook; the Mitigation section ranked lower.
- **Options:** group results by runbook so the agent sees several candidates; let the agent request a section directly (`thread-pool-rejection#mitigation`).

### D20. Structured JSON report with citations checked in code — Proposed (T11)
- **Why:** structured output can be graded automatically. Every cited id must have come back from a tool in this run; unknown ids are removed and counted as hallucinated citations. Enforced in code, not just requested in the prompt.

### D21. Separate `evidence` (cause) from `impact` (downstream symptoms) — Open
- **Problem (T2):** I cited a search-svc 503 line; it's valid, but ground truth counts only cause-side lines, so my evidence precision was 2/3.
- **Option A:** cite only cause-side lines. **Option B (leaning):** two fields, `evidence` and `impact`; only `evidence` counts toward precision. B matches how engineers write postmortems.

---

## Engineering

### D22. Python, not Java — Accepted
- **Why:** the AI tooling (MCP SDK, sentence-transformers, eval and tracing libraries) is Python-first, and most AI engineering roles ask for Python.

### D23. Offline tests with fakes — Accepted
- **Why:** unit tests use `HashEmbedder` and an in-memory `LocalBackend`, so they run anywhere in seconds without Elasticsearch, model downloads or API keys.
- **Trade-off:** `HashEmbedder` isn't semantic; numbers from it are never reported.

### D24. Copilot works comment-first on core files — Accepted
- **Why:** I'm new to agent code. I outline each core function as comments; Copilot writes code under them and explains it. I decide the design and can explain every line.
