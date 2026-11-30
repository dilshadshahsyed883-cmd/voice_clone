# Edge TTS — manual VPS release structure

Parity references: ClipCutter main e9469b58ea69bcf474c830f251b967f2a516f9a7, ClipCutterWeb/deploy/guarded-release.sh, nginx-cutover.sh, host-audit.sh and systemd unit; Concat main concat-web/deploy/RELEASE_GATES.md and concat-web.service. Use their manual exact-main-SHA, isolated release, rollback and separate HTTPS activation pattern. No GitHub Actions SSH, automatic deploy, Docker or Salad GPU.

| Purpose | Edge-only identity |
| --- | --- |
| Public host | https://edge.scenebuilder.online |
| Loopback | 127.0.0.1:18875 (proposed, verify free on VPS before use) |
| Unit | edge-tts-web.service |
| User | edgettsweb |
| Source releases | /srv/edge-tts-web/releases/<40-hex-main-SHA>/edge_tts |
| Active symlink | /srv/edge-tts-web/current |
| Private persistent data | /var/lib/edge-tts-web |
| Environment | /etc/edge-tts-web/edge-tts-web.env (root 0600) |
| Backups | /var/backups/edge-tts-web |
| Deploy helper | /usr/local/sbin/edge-tts-web-deploy |
| Nginx site | /etc/nginx/sites-available/edge-tts-web.conf |

## Gates — source implementation available; production acceptance pending

The backend and web API are now present. deploy/release-ready.py provides --source (offline tests verify API, quotas, no login, same-origin mutation defense, bounded jobs/storage, real file safety) and --offline-state <data-root> (reject pending/processing jobs and unsafe/incompatible database migrations). The guarded helper intentionally checks these files BEFORE host writes. A first deployment or update must also pass source tests; no live backend or test pass is implied. Existing active releases are blocked from staging until the operator drains jobs and stops only Edge; add an atomic drain/maintenance gate before seamless upgrades. Never stop another service. Do not automatically purge or overwrite history, audio, config, releases or cache.

## Manual procedure after backend readiness and owner approval

1. Clone reviewed exact main SHA on VPS; run pinned deploy/host-audit.sh as root (read-only); verify DNS 137.74.162.143, free port 18875, resources, Nginx, existing app/concat/clip sites. If existing edge vhost is present, stop for a reviewed adoption flow instead of overwriting.
2. Run pinned sudo bash edge_tts/deploy/guarded-release.sh <SHA> bootstrap (isolated dirs, user, env, helper and unit, no service start).
3. Run sudo /usr/local/sbin/edge-tts-web-deploy <SHA> preflight then stage. Exact main, archive, source tests, per-release venv, backup, atomic symlink, loopback health and direct workspace smoke checks. No public Nginx modification by staging. Failed candidate retained; source symlink restored on failure. Database backup is separate, never silently restored over user data. A stopped prior service remains stopped on rollback.
4. Separately obtain/verify host-specific TLS certificate; run pinned sudo bash /srv/edge-tts-web/current/edge_tts/deploy/nginx-cutover.sh activate <SHA>. Requires no hostname conflict and verifies DNS/cert/key, loopback identity, HTTPS UI/API and existing app/concat/clip site responses. Rollback only managed Edge site using same originally activated SHA (marker must match; a later application release need not match the route's activation SHA). No Nginx restart, only tested reload.
5. Verify real live Edge synthesis, playback/download, browser refresh, history, public limits, TLS, health, and other sites. Public history is shared because user requested no username/password. Never store sensitive scripts. No production promotion until all gates pass.

Source tests must pass on the exact approved main SHA. Host scripts remain unexecuted on the production VPS. Live Edge synthesis, disk quota, ingress protections and browser acceptance are separate gates. Keep existing GPU image contract unchanged.

## Private workspace migration
Schema v2 isolates browser workspaces. Drain all jobs, retain pre-migration backup, and review/install the exact new guarded helper (helper file changes deliberately; compare before replacing). The helper probes unauthenticated 401 and authenticated loopback 200 for private routes. HTTPS browser smoke tests must use two independent cookie jars; neither can retrieve the other's records; an explicit share link is the only public audio exception. Do not revert to a pre-session release after v2 exists. Failure after migration must leave the service closed until a privacy-compatible fix is staged. No automatic deletion of existing audio; manually delete existing shared history before migration if desired. No recovery feature.

## Dependency reuse (owner approved)
For an unchanged requirements.txt and identical isolated system Python version, the deploy helper copies installed site-packages from the current release into a fresh release-specific venv, with its own interpreter entry points. No previous-release venv symlink or shared mutable installed packages; the previous release remains rollback-ready and independent. It rejects unsafe permissions, symlinks, incompatible Python and old-release references in path files. pip check and an offline requirements resolution must succeed before reuse, followed by every existing source gate. Changed requirements or any failed reuse check trigger a clean candidate venv and a normal install with an Edge-only persistent pip download cache at /srv/edge-tts-web/pip-cache (edgettsweb:700, outside live data and release directories). Cache is not automatically purged; it does not count against the user audio admission budget. A successful copy prints DEPENDENCIES_REUSED=PASS; fresh installation prints DEPENDENCIES_FRESH_INSTALL=PASS. Update the installed guarded helper from the exact reviewed main SHA before preflight. Queue drain, backup, tests, rollback and Nginx policy are unchanged. No service is deployed by CI.


## Registered-mode SaaS release hold

The existing helper and environment validator are anonymous-mode tools. They are not approved for registered schema 7 cutover. See ../SECURITY_RELEASE_AUDIT.md for Phase 07 remediation and mandatory Phase 08 gates. Do not enable the registered mode on the live data root using the current helper.

## CI-gated runtime reuse
The terminal stage verifies a successful exact-main SHA push of edge-tts-source-tests.yml before creating a candidate. The full regression suite runs once in CI, not on the VPS. Runtime dependencies are cached immutably under /srv/edge-tts-web/runtimes by requirements and host Python identity; do not remove any runtime referenced by a retained release. Existing queue drain, database checks, backup, mode approval, health and rollback gates remain mandatory. Groq encryption keys are included in the private backup. The earlier per-release copying procedure is superseded for new releases.
