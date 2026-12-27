---
id: tls-certificate-expired
title: Expired TLS certificate
services: [checkout-api, api-gateway, payments-svc]
tags: [tls, ssl, certificate, expiry, handshake, cert-manager]
last_reviewed: 2026-11-20
status: current
---
## Symptoms
- Calls to one host fail all at once (not gradually). `SSLHandshakeException`, `CERTIFICATE_VERIFY_FAILED`, `certificate expired`.
- Error rate jumps from 0 to near 100% for that dependency at a precise time (often midnight UTC).

## Diagnosis
1. `echo | openssl s_client -connect <host>:443 2>/dev/null | openssl x509 -noout -dates`.
2. Check cert-manager: `kubectl describe certificate <name>` and the issuer's events. Why did renewal fail?

## Mitigation
- Renew the certificate manually and roll the pods/ingress that serve it.
- Fix the renewal (issuer credentials, DNS challenge, rate limits).
- Alert on expiry at 14 and 7 days.

## Escalate
Customer-facing domain affected → SEV1, notify comms.
