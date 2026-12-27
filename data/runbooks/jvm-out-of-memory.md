---
id: jvm-out-of-memory
title: JVM OutOfMemoryError / OOMKilled pods
services: [payments-svc, inventory-svc, search-svc]
tags: [jvm, heap, oom, oomkilled, memory-leak, restart]
last_reviewed: 2026-10-28
status: current
---
## Symptoms
- Pods restart; exit code 137 (OOMKilled) or `java.lang.OutOfMemoryError: Java heap space`.
- Heap stays above 95% even after full GC before the crash.

## Diagnosis
1. Exit code 137 with no Java OOM → container limit too low vs. heap + off-heap. Java OOM → heap problem.
2. Get the heap dump (`-XX:+HeapDumpOnOutOfMemoryError`) and open it in Eclipse MAT. Look at dominator tree.
3. Typical culprits: unbounded caches/maps, loading a whole result set into memory, large request bodies.

## Mitigation
- Short term: raise memory limit and restart, or roll back the release that introduced the growth.
- Fix: bound caches (Caffeine `maximumSize`), stream large results, set `-Xmx` ≈ 75% of the container limit.

## Escalate
Restart loop on more than half the pods → SEV1.
