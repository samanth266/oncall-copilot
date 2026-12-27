---
id: crashloop-liveness-probe
title: CrashLoopBackOff from liveness probe
services: [auth-svc, checkout-api]
tags: [kubernetes, liveness, probe, crashloopbackoff, startup, restart]
last_reviewed: 2026-10-06
status: current
---
## Symptoms
- Pods in CrashLoopBackOff, restarting every minute or so, but the app logs no fatal error.
- `Liveness probe failed: context deadline exceeded` just before each restart.

## Diagnosis
1. `kubectl describe pod`: look at probe failures and restart reasons.
2. Compare app startup time (`application started in Ns`) with the probe's `initialDelaySeconds` + `failureThreshold * periodSeconds`.
3. Does `/health` call dependencies? A slow dependency then kills healthy pods.

## Mitigation
- Add a `startupProbe` with enough budget for cold start.
- Make liveness cheap and dependency-free; put dependency checks in readiness.

## Escalate
All replicas crashlooping → SEV1.
