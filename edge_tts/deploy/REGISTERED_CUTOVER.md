# Registered-mode cutover runbook — Phase 08

Status: candidate tooling only. Do not change the active service or environment until exact-head CI passes and owner authorizes the actual maintenance window. Existing anonymous production remains supported and is the default. GitHub Actions do not deploy.

## Before cutover
- Pass the full source workflow including real Chromium on the exact reviewed PR head; merge only after passing. Verify source CI again on the exact resulting main SHA.
- Establish commercial-use authorization for the actual voice service, verify live HTTPS staging synthesis and browser tests, configure and verify SMTP delivery and password recovery in isolated staging, approve fair use, retention, refund and commission policies, and test a compatible rollback/forward-fix plan.
- Stage rehearsal on a separate private data root and service instance, not the production SQLite file. Preserve original scripts, audio, environment and releases. The standard host helper targets only existing Edge production paths, not a separate staging instance.
- Arrange ingress maintenance (block public mutation/registration requests and verify that gate externally). Drain queued and processing jobs and stop only edge-tts-web.service. Never stop other services. Existing Nginx config must be valid; the deploy helper does not implement or remove ingress maintenance. Do not create an approval record before checks actually pass.

## Root-only configuration
The validator accepts the existing exact environment plus EDGE_TTS_ACCOUNT_MODE=registered, the five EDGE_TTS_SMTP_* keys (HOST, FROM, USER, PASSWORD, PORT=465 or 587) and optional EDGE_TTS_BASIC_VOICES. Simple literal assignments only (no whitespace, quotes or backslashes). Existing config owner root, mode 0600, single link. Keep credentials off GitHub and out of shell history.

A root-owned 0600 /etc/edge-tts-web/registered-release.approval is required for registered preflight/stage. The file must contain exactly:
- APPROVED_SHA=<reviewed exact 40-hex main SHA>
- COMMERCIAL_PROVIDER_AUTHORIZED=yes
- SMTP_DELIVERY_VERIFIED=yes
- POLICIES_APPROVED=yes
- HTTPS_STAGING_VERIFIED=yes
- MAINTENANCE_GATE_VERIFIED=yes
- ROLLBACK_PLAN_APPROVED=yes

These are human attestations, not independent verification or an authorization substitute. No approval file is created by this project. Do not fill yes for uncompleted checks.

## Execution after approval
Use pinned reviewed main source and compare/install its guarded helper as root (0750); do not download a moving branch into a privileged execution pipeline. Run preflight, then stage only after queue drain and service stop. The helper checks exact remote main, validated env and approval, database integrity/schema and drained jobs, isolated dependencies, all offline tests, SQLite backup, symlink promotion, health and unauthenticated access restrictions. Existing anonymous cookies and share links are invalidated by schema migration; old private data is not reassigned to registered users. A registered schema cannot be opened by anonymous mode. Never silently restore a pre-cutover backup over new user/payment data.

On any registered promotion failure, keep the service stopped and retain the candidate, backups and data for investigation. Recovery requires a reviewed compatible forward repair or specifically approved offline restoration before any new production writes. Do not restart an older anonymous binary against registered data. Existing Nginx and unrelated services remain unchanged by the helper.

After loopback smoke success, while ingress remains restricted, verify actual HTTPS registration/email, login/reset, two-account privacy, admin MFA, all user/admin tabs, real TTS, playback/download, manual payment and refund in staging, quota and storage/load behavior. Provision a verified admin securely (no default credentials). Only then remove maintenance through separately reviewed host actions and verify health on public and other sites. Record exact SHA and backup paths; retain verified rollback assets. No live transfer/payout testing without explicit operator approval.

## Outstanding limitations
No VPS shell is available through this GitHub integration. No actual preflight, host backup, SMTP configuration, maintenance, migration, deployment, payment, production login, or cookie expiration has occurred. Actual commercial permission, policies, and operator attestations remain external requirements.
