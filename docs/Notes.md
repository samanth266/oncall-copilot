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