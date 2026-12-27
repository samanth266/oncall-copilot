---
id: es-disk-watermark
title: Elasticsearch disk watermark / read-only index block
services: [es-cluster, search-svc, ingest-pipeline]
tags: [elasticsearch, disk, watermark, read-only, indexing, 429]
last_reviewed: 2026-10-20
status: current
---
## Symptoms
- Indexing fails with 429 `TOO_MANY_REQUESTS/12/disk usage exceeded flood-stage watermark`.
- New documents are not searchable; searches still work.
- Node logs mention high or flood-stage watermark.

## Diagnosis
1. `GET _cat/allocation?v` to see disk usage per node.
2. Find which indices are blocked: `GET */_settings/index.blocks*`.
3. Find what is using the space: old time-series indices, an ILM policy that stopped running, a huge reindex.

## Mitigation
- Free space: delete or shrink old indices, fix ILM.
- Clear the block: `PUT <index>/_settings {"index.blocks.read_only_allow_delete": null}` (newer versions clear it automatically once usage drops).
- Add disk or nodes if growth is organic.

## Escalate
Disk above 95% on more than one node → page platform.
