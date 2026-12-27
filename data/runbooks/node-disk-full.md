---
id: node-disk-full
title: Host or volume disk full
services: [ingest-pipeline, notification-worker, order-db]
tags: [disk, no-space-left, logs, logrotate, wal, volume]
last_reviewed: 2026-09-22
status: current
---
## Symptoms
- `No space left on device`; writes fail; process crashes and can't restart.
- Postgres: `could not write to file pg_wal/...`.

## Diagnosis
1. `df -h` and `du -xh / | sort -h | tail -20` on the host.
2. Usual suspects: application logs (debug left on), broken logrotate, Postgres WAL piling up behind a stuck replication slot, core dumps.

## Mitigation
- Free space safely: compress/delete old logs. NEVER delete WAL files by hand.
- Fix logrotate; turn debug logging off; drop stuck replication slots after confirming.
- Alert at 80% disk.

## Escalate
Database volume full → SEV1, page the DBA.
