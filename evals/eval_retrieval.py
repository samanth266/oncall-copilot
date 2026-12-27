"""Retrieval eval for the held-out (open) incidents. No LLM involved.

For each open incident we search with only what on-call would have at page time: the alert title.
  runbooks : is the correct runbook in the top k? (recall@1/3/5, MRR). Also counts how often a
             DEPRECATED runbook outranks the correct one (feeds the "stale runbook" story).
  incidents: do the top 5 similar past incidents share the true root cause? (hit@1, precision@5)
  logs     : in a ±30 min window, WARN/ERROR only, how many of the top 20 lines are real signal?

Usage:  python -m evals.eval_retrieval --backend local|es [--out evals/results/x.json]
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta
from pathlib import Path

from oncall.config import GENERATED_DIR, INCIDENTS_INDEX, LOGS_INDEX, RUNBOOKS_INDEX
from oncall.corpus import read_jsonl
from oncall.embed import get_embedder
from oncall.search.base import Filters, hybrid
from oncall.search.factory import make_backend

MODES = ["keyword", "vector", "hybrid"]


def _search(backend, mode, index, query, k, f=None):
    return hybrid(backend, index, query, k, f) if mode == "hybrid" else getattr(backend, mode)(index, query, k, f)


def _dedupe_runbooks(hits):
    seen, out = set(), []
    for h in hits:
        rid = h.doc["runbook_id"]
        if rid not in seen:
            seen.add(rid)
            out.append((rid, h.doc["status"]))
    return out


def _iso(ts: str, minutes: int) -> str:
    return (datetime.fromisoformat(ts.replace("Z", "+00:00")) + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def _window(inc, minutes=30):
    return Filters(levels=["WARN", "ERROR"], start=_iso(inc["alert_at"], -minutes), end=_iso(inc["alert_at"], minutes))


def _query(backend, inc, strategy):
    """title: alert title only. title+logs: a fixed two-step pipeline (search logs in the alert
    window, append the top 5 ERROR/WARN lines to the query). The week-2 agent should beat both."""
    if strategy == "title":
        return inc["title"]
    lines = backend.keyword(LOGS_INDEX, f"{inc['title']} error exception failed", 5, _window(inc))
    return inc["title"] + "\n" + "\n".join(h.doc["message"] for h in lines)


def run(backend, open_incidents, truth, strategy="title"):
    report = {}
    queries = {inc["id"]: _query(backend, inc, strategy) for inc in open_incidents}
    for mode in MODES:
        r = {"rb_recall@1": 0, "rb_recall@3": 0, "rb_recall@5": 0, "rb_mrr": 0.0, "rb_stale_above_correct": 0,
             "inc_hit@1": 0, "inc_precision@5": 0.0}
        misses = []
        for inc in open_incidents:
            t = truth[inc["id"]]
            q = queries[inc["id"]]

            ranked = _dedupe_runbooks(_search(backend, mode, RUNBOOKS_INDEX, q, 40))
            ids = [rid for rid, _ in ranked]
            rank = ids.index(t["runbook_id"]) + 1 if t["runbook_id"] in ids else None
            for kk in (1, 3, 5):
                r[f"rb_recall@{kk}"] += int(rank is not None and rank <= kk)
            r["rb_mrr"] += 1 / rank if rank else 0
            if any(st == "deprecated" for _, st in ranked[: (rank or len(ranked)) - 1]):
                r["rb_stale_above_correct"] += 1
            if rank != 1:
                misses.append({"incident": inc["id"], "query": inc["title"], "want": t["runbook_id"], "got": ids[:3], "rank": rank})

            sim = _search(backend, mode, INCIDENTS_INDEX, q, 5)
            same = [h.doc["runbook_id"] == t["runbook_id"] for h in sim]
            r["inc_hit@1"] += int(bool(same) and same[0])
            r["inc_precision@5"] += sum(same) / 5

        n = len(open_incidents)
        report[mode] = {k: round(v / n, 3) for k, v in r.items()}
        report[mode]["runbook_misses"] = misses

    # Logs are keyword-only, so one row.
    prec, hit = 0.0, 0
    for inc in open_incidents:
        t = truth[inc["id"]]
        hits = backend.keyword(LOGS_INDEX, inc["title"], 20, _window(inc))
        sig = set(t["signal_log_ids"])
        good = [h.id in sig for h in hits]
        prec += sum(good) / 20
        hit += int(any(good[:10]))
    report["logs_keyword"] = {"precision@20": round(prec / len(open_incidents), 3),
                              "hit@10": round(hit / len(open_incidents), 3)}
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", choices=["local", "es"], default="local")
    ap.add_argument("--query", choices=["title", "title+logs"], default="title")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()

    open_incidents = read_jsonl(GENERATED_DIR / "open_incidents.jsonl")
    truth = {t["id"]: t for t in read_jsonl(GENERATED_DIR / "ground_truth.jsonl")}
    report = run(make_backend(a.backend), open_incidents, truth, a.query)
    report["meta"] = {"backend": a.backend, "embedder": get_embedder().name, "query": a.query,
                      "n_open_incidents": len(open_incidents)}

    print(f"\n{len(open_incidents)} open incidents | backend={a.backend} | embedder={report['meta']['embedder']}"
          f" | query={a.query}\n")
    cols = ["rb_recall@1", "rb_recall@3", "rb_recall@5", "rb_mrr", "rb_stale_above_correct", "inc_hit@1", "inc_precision@5"]
    print(f"{'mode':8s} " + " ".join(f"{c:>22s}" for c in cols))
    for m in MODES:
        print(f"{m:8s} " + " ".join(f"{report[m][c]:>22.3f}" for c in cols))
    print(f"\nlogs (keyword, ±30min, WARN/ERROR): {report['logs_keyword']}")
    print("\nFirst runbook misses (hybrid) — read these, they are your error analysis:")
    for m in report["hybrid"]["runbook_misses"][:8]:
        print(f"  {m['incident']} {m['query']!r}: want {m['want']} (rank {m['rank']}), got {m['got']}")

    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(report, indent=2))
        print(f"\nsaved {a.out}")


if __name__ == "__main__":
    main()
