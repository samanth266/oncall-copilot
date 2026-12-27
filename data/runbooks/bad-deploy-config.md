---
id: bad-deploy-config
title: Bad deploy / missing configuration
services: [checkout-api, auth-svc, inventory-svc]
tags: [deploy, release, rollback, config, readiness, startup]
last_reviewed: 2026-12-01
status: current
---
## Symptoms
- Errors or failing readiness start minutes after a deploy.
- Startup logs: `required configuration not set`, `Failed to bind properties`, `value is missing`.

## Diagnosis
1. What changed? Find the deploy event and version in the logs right before the first error.
2. Diff the config the new version expects against what is set in the environment.
3. Check whether only new pods fail (old pods still serving) — confirms the release is the trigger.

## Mitigation
- ROLL BACK FIRST, investigate second.
- Add the missing config, redeploy.
- Add startup config validation and a canary stage to the pipeline.

## Escalate
Rollback fails → SEV1, page the release manager.
