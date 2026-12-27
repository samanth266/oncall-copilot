"""Failure scenarios. Each one maps to exactly one current runbook (its `id`).

Design rules that keep the dataset honest:
  * Alert titles describe the SYMPTOM ("p99 latency high on checkout-api"), never the cause.
    The agent has to find the cause in the logs.
  * Cause logs often live on a DIFFERENT service than the alerting one (e.g. checkout-api
    alerts, but the evidence is on order-db). That is what makes triage hard.
  * Several scenarios share vocabulary ("timeout", "latency") so keyword search alone
    can't trivially win. Hybrid retrieval has to earn its keep.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Callable

SERVICES = [
    "checkout-api", "payments-svc", "inventory-svc", "search-svc",
    "notification-worker", "auth-svc", "ingest-pipeline", "order-db",
    "es-cluster", "kafka-cluster", "redis-cache", "api-gateway",
]


@dataclass
class Scenario:
    id: str                      # == runbook id
    symptom_services: list[str]  # where the alert fires
    cause_service: str | Callable[[str], str]  # where the evidence lives
    alerts: list[str]            # alert title templates
    signal: list[tuple[str, str]]  # (level, message template), emitted in order, repeated
    cause: str                   # ground-truth root cause template
    resolution: str
    params: Callable[[random.Random], dict] = field(default=lambda r: {})

    def cause_for(self, symptom: str) -> str:
        return self.cause_service(symptom) if callable(self.cause_service) else self.cause_service


def _ip(r): return f"10.{r.randint(0, 3)}.{r.randint(0, 255)}.{r.randint(2, 254)}"


SCENARIOS: list[Scenario] = [
    Scenario(
        id="kafka-consumer-lag",
        symptom_services=["notification-worker", "ingest-pipeline"],
        cause_service=lambda s: s,
        alerts=["{svc} events delayed by more than {mins} minutes",
                "Notifications arriving late from {svc}",
                "{svc} throughput dropped below SLO"],
        signal=[("WARN", "consumer group {group} lag={lag} on topic {topic} partition {part}"),
                ("WARN", "poll loop took {poll}ms, exceeding max.poll.interval.ms=300000"),
                ("ERROR", "consumer {group} member left group: rebalance in progress"),
                ("INFO", "partitions revoked: [{topic}-{part}] reassigning")],
        cause="Consumer group {group} fell behind on {topic}: slow per-record processing caused poll-interval timeouts and repeated rebalances.",
        resolution="Scaled consumers to match partition count, reduced max.poll.records, fixed slow downstream call.",
        params=lambda r: {"group": r.choice(["notif-cg", "ingest-cg"]), "topic": r.choice(["order-events", "user-events"]),
                          "lag": r.randint(80_000, 900_000), "part": r.randint(0, 11), "poll": r.randint(310_000, 600_000),
                          "mins": r.choice([10, 15, 30])},
    ),
    Scenario(
        id="kafka-under-replicated-partitions",
        symptom_services=["ingest-pipeline", "checkout-api"],
        cause_service="kafka-cluster",
        alerts=["{svc} producer errors spiking", "{svc} failing to publish events",
                "Event publish latency high on {svc}"],
        signal=[("ERROR", "broker {broker} unreachable: connection to node {broker} could not be established"),
                ("WARN", "partition {topic}-{part} ISR shrunk from [1,2,3] to [{isr}]"),
                ("WARN", "UnderReplicatedPartitions={urp} on cluster"),
                ("ERROR", "NOT_ENOUGH_REPLICAS: messages rejected since there are fewer in-sync replicas than required min.insync.replicas=2")],
        cause="Kafka broker {broker} went down; partitions dropped below min.insync.replicas and producers with acks=all were rejected.",
        resolution="Restarted broker {broker} after freeing its disk, waited for ISR to recover, reassigned leaders.",
        params=lambda r: {"broker": r.randint(1, 3), "topic": "order-events", "part": r.randint(0, 11),
                          "isr": r.choice(["1", "3"]), "urp": r.randint(12, 48)},
    ),
    Scenario(
        id="es-cluster-red",
        symptom_services=["search-svc"],
        cause_service="es-cluster",
        alerts=["{svc} returning 503 on search", "Search results empty for some queries on {svc}",
                "{svc} error rate above 5%"],
        signal=[("ERROR", "cluster health status changed from [YELLOW] to [RED]"),
                ("WARN", "shard [{index}][{shard}] primary unassigned: reason=NODE_LEFT"),
                ("ERROR", "all shards failed for index [{index}]: SearchPhaseExecutionException"),
                ("WARN", "node {node} left the cluster, reason: followers check retry count exceeded")],
        cause="Elasticsearch data node {node} left the cluster; primary shards of {index} became unassigned and the cluster went RED.",
        resolution="Brought {node} back, used cluster allocation explain, added a replica to {index}.",
        params=lambda r: {"index": r.choice(["products-v7", "catalog-2026"]), "shard": r.randint(0, 4),
                          "node": f"es-data-{r.randint(1, 5)}"},
    ),
    Scenario(
        id="es-disk-watermark",
        symptom_services=["search-svc", "ingest-pipeline"],
        cause_service="es-cluster",
        alerts=["{svc} indexing requests failing", "{svc} writes rejected with 429",
                "New documents not searchable on {svc}"],
        signal=[("WARN", "high disk watermark [90%] exceeded on node {node}, shards will be relocated away"),
                ("ERROR", "flood stage disk watermark [95%] exceeded on {node}, all indices on this node will be marked read-only"),
                ("ERROR", "index [{index}] blocked by: [TOO_MANY_REQUESTS/12/disk usage exceeded flood-stage watermark, index has read-only-allow-delete block]")],
        cause="Disk on {node} crossed the flood-stage watermark, so Elasticsearch put a read-only-allow-delete block on {index}.",
        resolution="Deleted old indices via ILM, added disk, cleared the index block.",
        params=lambda r: {"node": f"es-data-{r.randint(1, 5)}", "index": r.choice(["logs-app-2026.12", "products-v7"])},
    ),
    Scenario(
        id="db-connection-pool-exhausted",
        symptom_services=["checkout-api", "payments-svc", "inventory-svc"],
        cause_service=lambda s: s,
        alerts=["p99 latency high on {svc}", "{svc} 500 errors increasing", "{svc} request timeouts"],
        signal=[("WARN", "HikariPool-1 - Connection is not available, request timed out after 30000ms (total={pool}, active={pool}, idle=0, waiting={wait})"),
                ("ERROR", "SQLTransientConnectionException: HikariPool-1 - Connection is not available"),
                ("WARN", "HikariPool-1 - Thread starvation or clock leap detected")],
        cause="DB connection pool (max {pool}) exhausted on {svc}; a code path held connections across a slow external call.",
        resolution="Released connections before the external call, raised pool size modestly, added pool metrics alert.",
        params=lambda r: {"pool": r.choice([10, 20, 30]), "wait": r.randint(40, 300)},
    ),
    Scenario(
        id="db-slow-query-missing-index",
        symptom_services=["checkout-api", "inventory-svc"],
        cause_service="order-db",
        alerts=["p99 latency high on {svc}", "{svc} request timeouts", "{svc} slow responses after release"],
        signal=[("WARN", "duration: {ms} ms  statement: SELECT * FROM {table} WHERE {col} = $1"),
                ("WARN", "seq scan on {table} rows={rows}"),
                ("WARN", "checkpoints are occurring too frequently, CPU at {cpu}%")],
        cause="New query on {table} filtering by {col} had no index; sequential scans over {rows} rows saturated order-db CPU.",
        resolution="Created index concurrently on {table}({col}), added query plan check to CI.",
        params=lambda r: {"ms": r.randint(4000, 25000), "table": r.choice(["orders", "order_items"]),
                          "col": r.choice(["customer_email", "created_at", "status"]), "rows": r.randint(2_000_000, 40_000_000),
                          "cpu": r.randint(92, 100)},
    ),
    Scenario(
        id="jvm-out-of-memory",
        symptom_services=["payments-svc", "inventory-svc", "search-svc"],
        cause_service=lambda s: s,
        alerts=["{svc} pods restarting", "{svc} availability below SLO", "{svc} 502 from gateway"],
        signal=[("ERROR", "java.lang.OutOfMemoryError: Java heap space"),
                ("WARN", "heap usage {heap}% after full GC"),
                ("ERROR", "Container {svc} OOMKilled, exit code 137"),
                ("INFO", "Dumping heap to /tmp/java_pid1.hprof")],
        cause="{svc} JVM ran out of heap: an unbounded in-memory cache grew until full GC could not reclaim it.",
        resolution="Bounded the cache with size-based eviction, captured heap dump, set -Xmx to 75% of container limit.",
        params=lambda r: {"heap": r.randint(96, 99)},
    ),
    Scenario(
        id="gc-pause-latency",
        symptom_services=["search-svc", "payments-svc"],
        cause_service=lambda s: s,
        alerts=["p99 latency high on {svc}", "{svc} latency spikes every few minutes", "{svc} health checks flapping"],
        signal=[("WARN", "GC pause (G1 Evacuation Pause) {pause}ms"),
                ("WARN", "[gc] Pause Full (Allocation Failure) {full}ms"),
                ("WARN", "JvmGcMonitorService: [gc][old] duration [{full}ms], collections [1]")],
        cause="Long GC pauses on {svc} ({full}ms full GCs) from a large heap with high allocation rate stalled request threads.",
        resolution="Tuned G1 (MaxGCPauseMillis), reduced allocation in hot path, right-sized heap.",
        params=lambda r: {"pause": r.randint(400, 1500), "full": r.randint(3000, 12000)},
    ),
    Scenario(
        id="tls-certificate-expired",
        symptom_services=["checkout-api", "api-gateway"],
        cause_service=lambda s: s,
        alerts=["{svc} calls to payments failing", "Spike of 5xx on {svc}", "{svc} upstream connect errors"],
        signal=[("ERROR", "javax.net.ssl.SSLHandshakeException: PKIX path validation failed: certificate expired on {date}"),
                ("ERROR", "upstream connect error or disconnect/reset before headers. reset reason: TLS error: CERTIFICATE_VERIFY_FAILED"),
                ("WARN", "certificate for {host} expired {days} hours ago")],
        cause="The TLS certificate for {host} expired on {date}; automatic renewal had silently failed.",
        resolution="Renewed and redeployed the certificate, fixed cert-manager issuer, added expiry alert at 14 days.",
        params=lambda r: {"host": "payments.internal", "date": "2026-11-30T00:00:00Z", "days": r.randint(1, 20)},
    ),
    Scenario(
        id="dns-resolution-failure",
        symptom_services=["notification-worker", "checkout-api", "auth-svc"],
        cause_service=lambda s: s,
        alerts=["{svc} cannot reach dependencies", "{svc} intermittent connection failures", "{svc} error rate above 5%"],
        signal=[("ERROR", "java.net.UnknownHostException: {host}: Temporary failure in name resolution"),
                ("WARN", "dns lookup for {host} timed out after 5000ms (server {dns})"),
                ("ERROR", "getaddrinfo EAI_AGAIN {host}")],
        cause="CoreDNS pods were overloaded (ndots:5 search-domain amplification), causing intermittent resolution failures for {host}.",
        resolution="Scaled CoreDNS, enabled NodeLocal DNSCache, used FQDNs with trailing dot.",
        params=lambda r: {"host": r.choice(["smtp.relay.internal", "payments.internal", "redis-cache.prod.svc"]),
                          "dns": "10.96.0.10"},
    ),
    Scenario(
        id="bad-deploy-config",
        symptom_services=["checkout-api", "auth-svc", "inventory-svc"],
        cause_service=lambda s: s,
        alerts=["{svc} pods failing readiness after deploy", "{svc} error rate spiked after release {ver}",
                "{svc} availability dropped"],
        signal=[("INFO", "deploy {ver} started by ci-bot, image {svc}:{ver}"),
                ("ERROR", "Failed to bind properties under '{prop}': value is missing"),
                ("ERROR", "Application run failed: required configuration '{prop}' not set"),
                ("WARN", "Readiness probe failed: HTTP probe failed with statuscode: 503")],
        cause="Release {ver} of {svc} expected new config key {prop}, which was not added to the production environment.",
        resolution="Rolled back to previous version, added the config key, added config validation to the deploy pipeline.",
        params=lambda r: {"ver": f"v{r.randint(2, 9)}.{r.randint(0, 40)}.{r.randint(0, 9)}",
                          "prop": r.choice(["payments.client.timeout", "feature.flags.url", "db.replica.url"])},
    ),
    Scenario(
        id="redis-cache-eviction",
        symptom_services=["checkout-api", "search-svc"],
        cause_service="redis-cache",
        alerts=["p99 latency high on {svc}", "{svc} database load doubled", "{svc} slow responses"],
        signal=[("WARN", "used_memory {mem}gb reached maxmemory, evicted_keys={evicted} in last minute"),
                ("WARN", "cache hit ratio dropped to {hit}%"),
                ("WARN", "OOM command not allowed when used memory > 'maxmemory'")],
        cause="redis-cache hit maxmemory; mass eviction dropped the hit ratio to {hit}% and the miss traffic overloaded the database.",
        resolution="Raised maxmemory, set TTLs on unbounded keys, added request coalescing for hot keys.",
        params=lambda r: {"mem": r.choice([4, 8, 16]), "evicted": r.randint(20_000, 400_000), "hit": r.randint(12, 45)},
    ),
    Scenario(
        id="upstream-rate-limited",
        symptom_services=["notification-worker", "payments-svc"],
        cause_service=lambda s: s,
        alerts=["{svc} failing to call external provider", "{svc} retries exhausted", "{svc} job backlog growing"],
        signal=[("WARN", "HTTP 429 Too Many Requests from {provider}, Retry-After: {retry}"),
                ("ERROR", "retries exhausted after 5 attempts calling {provider}"),
                ("WARN", "rate limit remaining=0 reset in {retry}s")],
        cause="{svc} exceeded {provider}'s rate limit after a retry storm with no backoff; every retry consumed more quota.",
        resolution="Added exponential backoff with jitter, honored Retry-After, added a client-side token bucket.",
        params=lambda r: {"provider": r.choice(["api.sendgrid.example", "api.stripe.example"]), "retry": r.randint(30, 600)},
    ),
    Scenario(
        id="node-disk-full",
        symptom_services=["ingest-pipeline", "notification-worker", "order-db"],
        cause_service=lambda s: s,
        alerts=["{svc} writes failing", "{svc} crashed and won't restart", "{svc} errors on file write"],
        signal=[("ERROR", "java.io.IOException: No space left on device"),
                ("WARN", "filesystem /var/lib usage {pct}% on host {host}"),
                ("ERROR", "could not write to file \"pg_wal/0000000100000A\": No space left on device")],
        cause="Disk on {host} filled to {pct}% because debug logging was left on and log rotation was misconfigured.",
        resolution="Cleared old logs, fixed logrotate, turned debug logging off, added disk alert at 80%.",
        params=lambda r: {"pct": r.choice([99, 100]), "host": f"ip-{r.randint(10, 99)}-0-{r.randint(1, 250)}"},
    ),
    Scenario(
        id="thread-pool-rejection",
        symptom_services=["search-svc", "api-gateway"],
        cause_service=lambda s: "es-cluster" if s == "search-svc" else s,
        alerts=["{svc} 429 responses spiking", "{svc} error rate above 5%", "{svc} requests rejected under load"],
        signal=[("WARN", "rejected execution of {task} on EsThreadPoolExecutor[name = {node}/search, queue capacity = 1000, active threads = {threads}, queued tasks = 1000]"),
                ("ERROR", "es_rejected_execution_exception: rejected execution"),
                ("WARN", "search thread pool queue full on {node}")],
        cause="A traffic burst filled the search thread-pool queue on {node}; Elasticsearch rejected requests with 429.",
        resolution="Added client-side backoff, spread shards more evenly, cached the expensive aggregation.",
        params=lambda r: {"task": "QueryFetchPhase", "node": f"es-data-{r.randint(1, 5)}", "threads": r.choice([13, 25])},
    ),
    Scenario(
        id="expired-service-credentials",
        symptom_services=["payments-svc", "inventory-svc", "ingest-pipeline"],
        cause_service=lambda s: s,
        alerts=["{svc} 401 errors calling dependencies", "{svc} authentication failures", "{svc} error rate above 5%"],
        signal=[("ERROR", "401 Unauthorized from {dep}: invalid_token (token expired at {ts})"),
                ("WARN", "failed to refresh credentials from secret store: secret {secret} version not found"),
                ("ERROR", "authentication failed for principal svc-{svc}")],
        cause="Credentials {secret} for {svc} were rotated in the secret store but the service kept a cached old version.",
        resolution="Restarted pods to pick up the new secret, fixed the secret watcher, added a token-expiry alert.",
        params=lambda r: {"dep": r.choice(["auth-svc", "kafka-cluster", "order-db"]), "ts": "2026-12-01T03:00:00Z",
                          "secret": r.choice(["svc-db-password", "svc-oauth-client"])},
    ),
    Scenario(
        id="crashloop-liveness-probe",
        symptom_services=["auth-svc", "checkout-api"],
        cause_service=lambda s: s,
        alerts=["{svc} pods restarting", "{svc} in CrashLoopBackOff", "{svc} capacity reduced"],
        signal=[("WARN", "Liveness probe failed: Get http://{ip}:8080/health: context deadline exceeded"),
                ("INFO", "Container {svc} failed liveness probe, will be restarted"),
                ("WARN", "Back-off restarting failed container {svc}"),
                ("INFO", "application started in {start}s")],
        cause="Liveness probe (initialDelay 10s) killed {svc} before startup finished ({start}s), causing a restart loop.",
        resolution="Added a startupProbe, made /health cheap and dependency-free.",
        params=lambda r: {"ip": _ip(r), "start": r.randint(25, 70)},
    ),
]

SCENARIO_BY_ID = {s.id: s for s in SCENARIOS}

# Background noise: normal-looking lines from every service, including harmless WARNs
# that look scary (red herrings). Real logs are mostly noise.
NOISE = [
    ("INFO", "GET /api/v1/{path} 200 {ms}ms"),
    ("INFO", "POST /api/v1/{path} 201 {ms}ms"),
    ("INFO", "health check ok"),
    ("DEBUG", "cache lookup key={path}:{n} hit=true"),
    ("INFO", "processed batch size={n} in {ms}ms"),
    ("WARN", "slow request GET /api/v1/{path} took {slow}ms"),            # red herring
    ("WARN", "retrying request to {dep} (attempt 1/3)"),                   # red herring
    ("WARN", "deprecated config key 'legacy.timeout' used"),               # red herring
    ("INFO", "scheduled job cleanup finished, removed {n} rows"),
    ("ERROR", "client closed request before response: GET /api/v1/{path}"),  # red herring
]
