---
id: gc-pause-latency
title: Long GC pauses causing latency spikes
services: [search-svc, payments-svc]
tags: [jvm, gc, g1, latency, pause, stop-the-world]
last_reviewed: 2026-09-30
status: current
---
## Symptoms
- p99 latency spikes at intervals; health checks flap during spikes.
- GC logs show multi-second `Pause Full` or long evacuation pauses.
- No errors from dependencies.

## Diagnosis
1. Correlate latency spikes with GC pause timestamps.
2. Check allocation rate and old-gen occupancy. Frequent full GCs mean the heap is too small or something is retaining objects.
3. If heap keeps growing between GCs, treat it as a leak (see `jvm-out-of-memory`).

## Mitigation
- Tune G1: `-XX:MaxGCPauseMillis=200`, check `InitiatingHeapOccupancyPercent`.
- Reduce allocation in the hot path (object reuse, avoid boxing, smaller response objects).
- Consider ZGC for large heaps on JDK 21+.

## Escalate
If tuning doesn't help within one release, involve the service owners for profiling.
