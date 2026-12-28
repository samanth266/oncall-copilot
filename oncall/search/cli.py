"""Poke at search by hand. This is how you build intuition before any LLM is involved.

  python -m oncall.search.cli runbooks "index read only after disk filled up"
  python -m oncall.search.cli incidents "checkout latency after release" --mode keyword
  python -m oncall.search.cli logs "429 rejected error" --around 2026-10-10T18:40:00Z --level WARN --level ERROR
  python -m oncall.search.cli logs "No space left" --service ingest-pipeline --around 2026-10-10T18:40:00Z --backend es

For logs, always pass --around (the alert time). Without it you search 90 days of unrelated incidents.
"""
import argparse
from datetime import datetime, timedelta

from oncall.config import INCIDENTS_INDEX, LOGS_INDEX, RUNBOOKS_INDEX
from oncall.search.base import Filters, hybrid
from oncall.search.factory import make_backend

INDEX = {"runbooks": RUNBOOKS_INDEX, "incidents": INCIDENTS_INDEX, "logs": LOGS_INDEX}


def _shift(ts: str, minutes: int) -> str:
    t = datetime.fromisoformat(ts.replace("Z", "+00:00")) + timedelta(minutes=minutes)
    return t.isoformat().replace("+00:00", "Z")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("index", choices=INDEX)
    ap.add_argument("query")
    ap.add_argument("--mode", choices=["keyword", "vector", "hybrid"], default="hybrid")
    ap.add_argument("--service", action="append", help="repeat for several services")
    ap.add_argument("--level", action="append", help="logs only, e.g. --level WARN --level ERROR")
    ap.add_argument("--around", help="logs only: alert time (ISO), searches a window around it")
    ap.add_argument("--before", type=int, default=30, help="minutes before --around (default 30)")
    ap.add_argument("--after", type=int, default=15, help="minutes after --around (default 15)")
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--backend", choices=["local", "es"], default="local")
    a = ap.parse_args()

    start = _shift(a.around, -a.before) if a.around else None
    end = _shift(a.around, a.after) if a.around else None
    f = Filters(services=a.service, levels=a.level, start=start, end=end)

    backend = make_backend(a.backend)
    index = INDEX[a.index]
    if a.mode == "hybrid" and index != LOGS_INDEX:
        hits = hybrid(backend, index, a.query, a.k, f)
    else:  # logs are keyword-only
        hits = backend.keyword(index, a.query, a.k, f) if index == LOGS_INDEX else getattr(backend, a.mode)(index, a.query, a.k, f)

    if not hits:
        print("no results")
    for h in hits:
        d = h.doc
        if index == LOGS_INDEX:
            print(f"{d['@timestamp']}  {d['service']:20s} {d['level']:5s}  {d['message'][:110]}   [id {h.id}]")
        else:
            print(f"{h.score:8.4f}  {h.id:45s}  {d['search_text'][:90]!r}")


if __name__ == "__main__":
    main()