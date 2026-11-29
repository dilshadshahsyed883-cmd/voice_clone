# Phase 07 — integrated security audit and release checklist

Scope: Edge TTS registered-mode candidate in PR #7, not the current production service. All test fixtures use disposable databases and mock mail/voice catalogs. No live transfers, customer credentials, SMTP delivery or commercial voice use were performed. A source review plus regression tests is not an independent penetration test.

## Remediations in this phase
- FastAPI validation errors no longer reflect input, including submitted passwords, verification tokens or private scripts. Generic 422 responses are returned with no-store.
- Account mode configuration rejects unknown values instead of silently selecting anonymous mode. Registered-mode paid entitlement is derived only from confirmed manual receipts; obsolete paid-plan cache values fail startup reconciliation. Test fixtures now use explicit receipt records.
- Administrator suspension revokes sessions and existing public audio shares, fails queued jobs and releases their reservations atomically. An already processing job may finish; this phase does not claim cancellation of an in-flight renderer or revocation of previously downloaded copies.
- Manual refund/chargeback references are unique per payment method; a repeated identical reversal remains idempotent. A duplicate reference for a different receipt is rejected. Existing duplicate reversal records must be reconciled before startup.
- Response defenses include CSP, frame denial, nosniff, restricted browser permissions, no-referrer, no-store on private routes and HSTS on the configured HTTPS origin. These do not replace the production TLS and ingress audit.
- Existing role checks, administrator TOTP, password hashing, token expiry, reset revocation, ownership, same-origin mutations, SQLite atomic quotas and payout reservations remain in regression scope.
- Source release gate now runs the entire offline suite instead of only test_backend.py.
- CI installs Chromium and runs a real browser against a disposable local FastAPI server. The browser test exercises registration, email-code verification using fixture mail, login, generator, plan display, referral/wallet views, profile editing, mobile layout, admin navigation, manual receipt confirmation, paid batch submission and legacy anonymous workspace. This is not a production browser or real synthesis test.

## Open production release gates (Phase 08)
1. Commercial authorization for the actual TTS provider and voice use must be documented. The open-source Python client license alone is not provider authorization. No paid launch until cleared, or an authorized provider replaces the unsupported service.
2. Configure real SMTP privately, verify delivery and recovery against the intended production sender, and test administrator provisioning/MFA recovery. Never place SMTP passwords or administrator secrets in GitHub.
3. Approve final product terms, privacy/retention, refund/downgrade policy, fair-use threshold, referral bonus expiry, commission hold and recurring commission rules. Customer-facing policy text and operator procedures must accurately reflect them.
4. Review production rate limits and abuse resistance: current process-global mutation/preview caps and per-email throttles are not distributed DDoS protection; public campaign visits are raw counts. Human review is required for multi-account referral fraud and external payment/payout verification.
5. Existing host helper and strict env validator still expect anonymous schema/session behavior and do not support registered-mode SMTP keys or schema 7 rollback. Do not use them to cut over registered production. Phase 08 needs reviewed compatible staging, backups, drain/maintenance gate, verified exact main SHA, compatible rollback, no silent old database restoration and live two-account privacy verification. Do not merge/deploy merely because source tests pass.
6. Verify live upstream synthesis/playback/download and real browser acceptance on the intended HTTPS staging endpoint, storage/retention load, disk safeguards, TLS, external delivery, and health of the unrelated VPS services.
7. Review repository branch protection separately; current draft PR is not a release authorization.

CI success must be checked for the exact candidate SHA. Until all release gates pass, preserve the existing anonymous production service, cookies, database and Nginx configuration.
