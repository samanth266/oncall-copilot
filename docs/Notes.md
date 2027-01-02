- Search 1: search-svc, WARN/ERROR, broad words. Found 503s and timeouts calling es-cluster starting at 18:38. Ignored legacy.timeout (started earlier, harmless deprecation warning).
- Hypothesis: the cause is in es-cluster.
- Found cause in ES logs: earch thread pool queue full, Elasticsearch's search thread pool queue filled up, so it rejected new search requests.
- Fix for alter: keep identity fields such as node, host and topic fixed per incident, and vary only numbers like counts and latencies.

Cause: a traffic burst filled the Elasticsearch search thread-pool queue; ES rejected searches; search-svc passed the failures on as 429s
Cause service: es-cluster
Runbook: thread-pool-rejection#mitigation
Evidence: 028a103caade3664 (first rejection, 18:36), a3d3356398dabc16 (es_rejected_execution_exception), e97aea7e1be40e76 (first 503 on search-svc, 18:38)
Ruled out: legacy.timeout deprecation warning (started earlier, harmless)

Agent workflow:
Read the alert, guessed "something behind search-svc is failing"	Plan
Broad search on the alerting service, followed the service it named	Investigate
Searched es-cluster and found the specific error	Investigate
Turned that error into runbook and incident queries	Query rewriting
Checked the timestamp order, ruled out the red herring	Verify
Wrote the cause, runbook and evidence ids	Report

-fixed bug:
While checking my manual investigation against ground truth, I found the data generator was randomizing node names on every log line, so logs and ground truth disagreed. I fixed it and added a regression test." Finding a bug in your own test data through evaluation is exactly what interviewers mean by error analysis.



## T4: retrieval eval (Elasticsearch + MiniLM, 35 open incidents)

- Title only (hybrid): recall@1 0.257, recall@5 0.771, MRR 0.475.
- Title + top 5 log lines (hybrid): recall@1 0.486, recall@5 0.686, MRR 0.600. Log evidence nearly doubles recall@1.
- Why recall@5 dropped: the fixed pipeline appends red-herring lines ("retrying request to X (attempt 1/3)", "slow request ... took Nms"). Their words match the upstream-rate-limited runbook, which ranked first in 7 of 8 misses.
- Log search with the alert title finds a real signal line in the top 10 for only 37% of incidents (precision@20 = 0.106).
- Deprecated runbooks outrank the current one in 23–29% of incidents.
- Kafka incidents (INC-1077, 1078, 1079, 1081) fail repeatedly: alert words ("throughput dropped below SLO") don't match runbook words ("consumer lag").
- 3 of 8 misses are at rank 2–3 (INC-1073, 1076, 1078): the re-ranker's target.
- Caution: 35 incidents, so each one is about 3 points. Differences under ~6 points may be noise.


Notes.md: one line: "Prediction: re-rank fixes close misses, not bad queries. Result: correct for title only; with logs, re-ranking hurt recall@1 because the query was noisy."

Tool errors go back to the model as messages, not as exceptions, so the agent can recover from bad tool calls. I only count them against the budget, so it can't loop forever on errors."

## T5–T6: re-ranking
- Prediction: re-ranking fixes close misses, not bad queries. Correct for title-only queries.
- With log lines in the query, recall@1 dropped (0.486 → 0.314): the cross-encoder read the red-herring lines.
- Re-ranking against the title only chose es-disk-watermark over thread-pool-rejection for the 429 alerts:
  the title can't separate them; the logs can. The re-ranker needs a short query containing the evidence.

## T7: MCP server
- VS Code Copilot investigated INC-1053 through my tools and got the cause, runbook and 6/6 evidence ids right.
- It separated cause lines from downstream symptoms on its own → supports the evidence/impact split.

## T8: first model call
- Gemini chose search_logs on search-svc (right), but with query "429" and a 10-minute window: the same dead
  end I hit in T2. The system prompt now says: empty query, WARN/ERROR, 30 min before to 15 min after.

## T10–T11: agent loop and reports
- First run: correct answer in 6 tool calls, but it created a ticket unprompted → create_ticket now needs --allow-ticket.
- It followed my T2 method exactly: empty-query log search → followed the clue to es-cluster → rewrote the
  error into runbook queries → similar incidents.
- The model put a category name ("Capacity Exhaustion") instead of a runbook id in root_cause_category, even
  after a validation error. An enum in the tool schema fixed it. Lesson: constrain the schema, don't just instruct.
- Early check: 4/4 incidents correct (1053, 1087, 1079, 1097), including 3 the retrieval baselines missed.
  Caveat: 4 incidents, and the synthetic cause lines are distinctive, so the full eval will likely be lower.

## T14–T16: full evaluation
- Single-shot and two-step scored 25.7% and 48.6%, the same as the T4 retrieval eval → the new runner grades consistently.
- Agent: 35/35 root causes, 100% evidence precision, median 4 tool calls and 24 s. Single-call RAG: 77% / 46%.
- The agent's only two "mistakes" were cause-service naming (payments vs. payments-svc; an external API).
  Fixed with an enum (D32). Constrain the schema, again.
- Ablation without past-incident lookup: still 100%. The investigation finds the cause; memory only saves a tool call.
- Without that tool, the model made up incident ids (INC-9999, INC-8821...). Validation caught all of them.
- 100% with and without memory also means this test set is too easy to separate agent designs → harder set is v1.1.