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