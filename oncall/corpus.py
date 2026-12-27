"""Turns generated data + runbooks into documents for each index, with one shared
definition of which fields are searched. Both backends use this, so they index the same thing."""
from __future__ import annotations

import json
from pathlib import Path

from oncall.config import GENERATED_DIR, INCIDENTS_INDEX, LOGS_INDEX, RUNBOOKS_INDEX
from oncall.runbooks import load_all

# Which text is keyword-searched and embedded, per index.
SEARCH_TEXT = {
    RUNBOOKS_INDEX: lambda d: d["text"],
    INCIDENTS_INDEX: lambda d: f"{d['title']}. Cause: {d['root_cause']} Resolution: {d['resolution']}",
    LOGS_INDEX: lambda d: d["message"],
}
# Which field holds the service(s), for filtering.
SERVICE_FIELD = {RUNBOOKS_INDEX: "services", INCIDENTS_INDEX: "service", LOGS_INDEX: "service"}
# Logs are keyword-only by default: 20k+ lines, and exact tokens (error codes, hostnames) matter most there.
EMBEDDED = {RUNBOOKS_INDEX, INCIDENTS_INDEX}


def read_jsonl(path: Path) -> list[dict]:
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def load_corpora(generated_dir: Path = GENERATED_DIR) -> dict[str, list[dict]]:
    corpora = {
        RUNBOOKS_INDEX: [c.to_doc() for c in load_all()],
        INCIDENTS_INDEX: read_jsonl(generated_dir / "incidents.jsonl"),
        LOGS_INDEX: read_jsonl(generated_dir / "logs.jsonl"),
    }
    for index, docs in corpora.items():
        for d in docs:
            d["search_text"] = SEARCH_TEXT[index](d)
    return corpora
