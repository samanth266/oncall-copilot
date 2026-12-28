"""Generate synthetic logs and incidents.

Outputs (in data/generated/):
  logs.jsonl            every log line (noise + failure signal), no labels
  incidents.jsonl       past, RESOLVED incidents with postmortem fields (the agent may search these)
  open_incidents.jsonl  held-out incidents as the agent would see them: alert only, no cause
  ground_truth.jsonl    answers for the open incidents (runbook id, cause, signal log ids). Evals only.

Usage:  python -m oncall.datagen.generate --incidents 120 --test-fraction 0.33 --seed 7
"""
from __future__ import annotations

import argparse
import json
import random
import uuid
from datetime import datetime, timedelta, timezone

from oncall.config import GENERATED_DIR
from oncall.datagen.scenarios import NOISE, SCENARIOS, SERVICES, Scenario

PATHS = ["orders", "cart", "items", "users/me", "search", "payments", "inventory/sku", "notifications"]
START = datetime(2026, 9, 1, tzinfo=timezone.utc)
# Scenario params that are measurements and may differ on every log line. Everything else
# (node names, hosts, topics, partitions, pool sizes...) is an identity and stays fixed per incident.
VARYING = {"lag", "poll", "ms", "rows", "cpu", "heap", "pause", "full", "evicted", "hit", "wait",
           "retry", "days", "urp", "start"}


def _fill(template: str, params: dict) -> str:
    return template.format(**params)


def _noise_params(r: random.Random) -> dict:
    return {"path": r.choice(PATHS), "ms": r.randint(3, 180), "slow": r.randint(1200, 2500),
            "n": r.randint(1, 500), "dep": r.choice(SERVICES)}


def _log(r, ts, service, level, message):
    return {"id": uuid.UUID(int=r.getrandbits(128)).hex[:16], "@timestamp": ts.isoformat().replace("+00:00", "Z"),
            "service": service, "host": f"{service}-{r.choice('abcdef')}{r.randint(1, 9)}", "level": level,
            "message": message, "trace_id": uuid.UUID(int=r.getrandbits(128)).hex}


def make_incident(r: random.Random, sc: Scenario, idx: int, alert_at: datetime):
    svc = r.choice(sc.symptom_services)
    cause_svc = sc.cause_for(svc)
    params = {"svc": svc, **sc.params(r)}
    title = _fill(r.choice(sc.alerts), params)

    logs, signal_ids = [], []
    window_start = alert_at - timedelta(minutes=20)
    window_end = alert_at + timedelta(minutes=25)
    span = (window_end - window_start).total_seconds()

    # Noise from the alerting service, the cause service and a few bystanders.
    bystanders = r.sample([s for s in SERVICES if s not in (svc, cause_svc)], 3)
    for service in {svc, cause_svc, *bystanders}:
        for _ in range(r.randint(25, 45)):
            lvl, tmpl = r.choice(NOISE)
            ts = window_start + timedelta(seconds=r.uniform(0, span))
            logs.append(_log(r, ts, service, lvl, _fill(tmpl, _noise_params(r))))

    # Failure signal: starts a few minutes BEFORE the alert, repeats through the window.
    first = alert_at - timedelta(minutes=r.randint(3, 12))
    t = first
    for _ in range(r.randint(3, 6)):
        for lvl, tmpl in sc.signal:
            t += timedelta(seconds=r.uniform(5, 60))
            # Vary only measurements line to line; identities (node, host, topic, index...) stay fixed
            # for the whole incident, so the logs agree with ground truth. sc.params(r) is still called
            # every line so the random sequence (and therefore every log id) is unchanged.
            fresh = sc.params(r)
            p = {**params, **{k: v for k, v in fresh.items() if k in VARYING}, "svc": svc}
            line = _log(r, t, cause_svc, lvl, _fill(tmpl, p))
            logs.append(line)
            signal_ids.append(line["id"])

    # If the cause lives elsewhere, the alerting service shows only downstream symptoms.
    if cause_svc != svc:
        for _ in range(r.randint(4, 10)):
            t2 = first + timedelta(seconds=r.uniform(60, 1500))
            msg = r.choice([f"timeout calling {cause_svc} after 5000ms",
                            f"circuit breaker OPEN for {cause_svc}",
                            f"upstream {cause_svc} returned 503"])
            logs.append(_log(r, t2, svc, r.choice(["WARN", "ERROR"]), msg))

    inc_id = f"INC-{1000 + idx}"
    resolved_at = alert_at + timedelta(minutes=r.randint(25, 180))
    incident = {
        "id": inc_id, "title": title, "service": svc,
        "alert_at": alert_at.isoformat().replace("+00:00", "Z"),
        "severity": r.choice(["SEV2", "SEV3", "SEV2", "SEV1"]),
    }
    truth = {
        "id": inc_id, "runbook_id": sc.id, "cause_service": cause_svc,
        "root_cause": _fill(sc.cause, params), "resolution": _fill(sc.resolution, params),
        "signal_log_ids": signal_ids, "resolved_at": resolved_at.isoformat().replace("+00:00", "Z"),
    }
    return incident, truth, logs


def generate(n_incidents: int, test_fraction: float, seed: int):
    r = random.Random(seed)
    # Round-robin so every scenario appears in both splits, then shuffle the order.
    order = [SCENARIOS[i % len(SCENARIOS)] for i in range(n_incidents)]
    r.shuffle(order)

    by_scenario: dict[str, list[int]] = {}
    for i, sc in enumerate(order):
        by_scenario.setdefault(sc.id, []).append(i)
    test_idx = set()
    for idxs in by_scenario.values():
        k = max(1, round(len(idxs) * test_fraction))
        test_idx.update(idxs[-k:])  # the LATEST occurrences are held out, like real life

    gap = timedelta(hours=(90 * 24) / n_incidents)
    past, open_, truths, all_logs = [], [], [], []
    for i, sc in enumerate(order):
        alert_at = START + gap * i + timedelta(minutes=r.randint(0, 120))
        inc, truth, logs = make_incident(r, sc, i, alert_at)
        all_logs.extend(logs)
        if i in test_idx:
            open_.append({**inc, "status": "open"})
            truths.append(truth)
        else:
            past.append({**inc, "status": "resolved", "runbook_id": truth["runbook_id"],
                         "cause_service": truth["cause_service"], "root_cause": truth["root_cause"],
                         "resolution": truth["resolution"], "resolved_at": truth["resolved_at"]})

    all_logs.sort(key=lambda d: d["@timestamp"])
    return past, open_, truths, all_logs


def _write(path, rows):
    with open(path, "w") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--incidents", type=int, default=120)
    ap.add_argument("--test-fraction", type=float, default=0.33)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()

    past, open_, truths, logs = generate(a.incidents, a.test_fraction, a.seed)
    GENERATED_DIR.mkdir(parents=True, exist_ok=True)
    _write(GENERATED_DIR / "incidents.jsonl", past)
    _write(GENERATED_DIR / "open_incidents.jsonl", open_)
    _write(GENERATED_DIR / "ground_truth.jsonl", truths)
    _write(GENERATED_DIR / "logs.jsonl", logs)
    print(f"past incidents={len(past)} open (held-out)={len(open_)} logs={len(logs)} -> {GENERATED_DIR}")


if __name__ == "__main__":
    main()