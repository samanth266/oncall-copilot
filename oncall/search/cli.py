"""Poke at search by hand. This is how you build intuition before any LLM is involved.

  python -m oncall.search.cli runbooks "index read only after disk filled up"
  python -m oncall.search.cli incidents "checkout latency after release" --mode keyword
  python -m oncall.search.cli logs "No space left" --service ingest-pipeline --backend es
"""
import argparse

from oncall.config import INCIDENTS_INDEX, LOGS_INDEX, RUNBOOKS_INDEX
from oncall.search.base import Filters, hybrid
from oncall.search.factory import make_backend

INDEX = {"runbooks": RUNBOOKS_INDEX, "incidents": INCIDENTS_INDEX, "logs": LOGS_INDEX}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("index", choices=INDEX)
    ap.add_argument("query")
    ap.add_argument("--mode", choices=["keyword", "vector", "hybrid"], default="hybrid")
    ap.add_argument("--service", action="append")
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--backend", choices=["local", "es"], default="local")
    a = ap.parse_args()

    backend = make_backend(a.backend)
    f = Filters(services=a.service)
    index = INDEX[a.index]
    if a.mode == "hybrid":
        hits = hybrid(backend, index, a.query, a.k, f)
    else:
        hits = getattr(backend, a.mode)(index, a.query, a.k, f)
    for h in hits:
        print(f"{h.score:8.4f}  {h.id:45s}  {h.doc['search_text'][:90]!r}")


if __name__ == "__main__":
    main()
