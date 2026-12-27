"""Load markdown runbooks and split them into section chunks for retrieval.

Why chunk by section: a query like "how do I clear a read-only index block" should land on
the Mitigation section, and the agent should be able to cite `es-disk-watermark#mitigation`.
Each chunk carries the runbook title so it still makes sense on its own.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from pathlib import Path

from oncall.config import RUNBOOK_DIR


@dataclass
class RunbookChunk:
    id: str            # "<runbook_id>#<section-slug>"
    runbook_id: str
    title: str
    section: str
    text: str          # what gets embedded and keyword-searched
    services: list[str]
    tags: list[str]
    last_reviewed: str
    status: str        # "current" | "deprecated"

    def to_doc(self) -> dict:
        return asdict(self)


def _parse_front_matter(raw: str) -> tuple[dict, str]:
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", raw, re.S)
    if not m:
        raise ValueError("runbook is missing front matter")
    meta = {}
    for line in m.group(1).splitlines():
        key, _, val = line.partition(":")
        val = val.strip()
        if val.startswith("[") and val.endswith("]"):
            val = [v.strip() for v in val[1:-1].split(",") if v.strip()]
        meta[key.strip()] = val
    return meta, m.group(2)


def load_runbook(path: Path) -> list[RunbookChunk]:
    meta, body = _parse_front_matter(path.read_text())
    # Text before the first "## " (e.g. a DEPRECATED banner) becomes an "overview" chunk.
    parts = re.split(r"^## +(.+)$", body, flags=re.M)
    sections = [("Overview", parts[0])] + list(zip(parts[1::2], parts[2::2]))
    chunks = []
    for heading, text in sections:
        text = text.strip()
        if not text:
            continue
        slug = re.sub(r"[^a-z0-9]+", "-", heading.lower()).strip("-")
        chunks.append(RunbookChunk(
            id=f"{meta['id']}#{slug}", runbook_id=meta["id"], title=meta["title"], section=heading,
            text=f"{meta['title']} | {heading}\n{text}", services=meta.get("services", []),
            tags=meta.get("tags", []), last_reviewed=meta.get("last_reviewed", ""),
            status=meta.get("status", "current"),
        ))
    return chunks


def load_all(directory: Path = RUNBOOK_DIR) -> list[RunbookChunk]:
    out = []
    for p in sorted(directory.glob("*.md")):
        out.extend(load_runbook(p))
    return out
