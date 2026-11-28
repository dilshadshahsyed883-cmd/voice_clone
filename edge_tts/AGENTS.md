# Edge TTS — permanent development and release rules

Scope: edge_tts/ in voice_clone. Approved by owner on 2026-11-28. This guidance does not alter repository-wide branch protection or other model branches.

## GitHub development
- main is the canonical source for Edge TTS. Integrate completed, reviewed and tested work into main; do not leave finished changes on a feature branch.
- Keep application changes within edge_tts/. A narrowly scoped root CI workflow may be changed only when needed for Edge TTS tests.
- Run Edge TTS source CI (Python, JavaScript, shell syntax, engine, SQLite/FastAPI and release gates). Require successful checks on the exact release SHA before deployment. No skipped CI for a production candidate.
- GitHub Actions are for source testing only: no automatic VPS deployment, SSH deployment, EXE builds, Docker builds or GHCR publishing for Edge TTS.
- Keep existing OmniVoice, Qwen, Voice Clone GPU image contracts, Salad containers, and other projects unchanged.
- Use Rajudesktop as a read-only engine reference; do not modify it as part of Edge TTS tasks.
- Preserve the initial deployed foundation compatibility files until advanced-runtime migration and rollback are independently verified.

## Manual VPS release
- Deploy only a reviewed, exact main SHA via the guarded manual VPS procedure in deploy/README.md. No moving branch labels in a release.
- Target edge.scenebuilder.online, independent service edge-tts-web.service and loopback port 18875 subject to host audit. Preserve Concat, ClipCutter and other VPS services.
- Maintain independent release directories, current symlink, persistent state and SQLite backup. Stage, test and check health before separate guarded Nginx/TLS activation. Preserve rollback compatibility; do not overwrite active data or other sites.
- V1 opens directly without username/password, using a 365-day Secure/HttpOnly signed anonymous workspace cookie. Enforce backend ownership on every private job/settings endpoint, fail closed on invalid sessions, and preserve public access only for explicit share links. Legacy shared records are never assigned to visitors. No rollback to pre-isolation binaries with private data. Enforce request, rate, queue, storage and same-origin safeguards.
- SQLite, audio, temporary caches, credentials and live state belong on the VPS, not GitHub. Never commit live user data.
- No claim of production readiness based only on offline CI; verify actual Edge synthesis and browser behavior.

## Approved retention policy
- Temporary Edge TTS GitHub Actions artifacts: 1 day if any are uploaded.
- Desired workflow-log retention: 7 days. Repository-level retention settings affect other workflows; do not change them without separate authorization and verification.
- VPS releases: retain latest verified stable and previous verified stable for rollback. Keep active candidates and failed candidates needed for review until explicitly safe to remove. Do not delete referenced releases or rollback dependencies.
- GitHub Release packaging is not required for Edge TTS.
- Preserve persistent SQLite and audio history. Retention of build outputs is not permission to delete user data.
- These are project rules; saving this file does not itself enforce GitHub settings, schedule cleanup, delete existing files, or deploy anything.
