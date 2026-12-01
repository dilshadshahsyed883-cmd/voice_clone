# Voice.Scene — Edge TTS web studio

Approved UI concept; implementation pending. This directory is the dedicated scope for the Edge TTS web application within voice_clone, not a GPU model runtime.

## UI
- One workspace: Edge TTS, large script editor, character count, Generate (limit 60,000 characters per generation).
- Right-side Settings and History tabs. No separate queue dashboard.
- Voice selection modal: search, two-column scrollable catalog, gender/language/country filters (All by default), favorites toggle, reset, sample playback, copy native voice ID, click to select and close.
- Fetch all supported voices dynamically from Edge TTS; no English-only restriction or hardcoded voice count. Persist voice selection, filters and favorites.
- History cards: script title, voice, status/progress, audio player and duration, download, share, restore script and voice, checkboxes, pagination. Three-dot menu on completed records: Rename and Delete only. Retry separately on failed jobs. Proposed bulk download/delete.
- Restore does not regenerate; rename preserves script and audio.

## Reuse
Source reference: Rajudesktop main, edge_voice_studio/core.py, engine.py, store.py and corresponding tests. Adapt, do not modify Rajudesktop. Preserve sentence-aware splitting (default 2,600 characters), ordered MP3 merge, atomic chunk writes, rolling parallelism (desktop default 10; validate VPS limits), 240-second timeout and three total attempts per chunk. Preserve completed chunks on retry and verify output before completion. Remove English-only validation only in the new app. No Whisper/SRT, PyInstaller, desktop GUI, or GPU dependency.

## Web runtime
Proposed FastAPI + HTML/CSS/JS, SQLite, FFmpeg; isolated storage, atomic job claims, duplicate submission prevention, direct access without username/password or login for initial V1, restart recovery, actual audio playback/download, revocable share links. Validate online service access, permitted usage and throttling before deploying. Target domain edge.scenebuilder.online. Hostinger screenshot shows A record edge -> 137.74.162.143, TTL 14400 seconds. Verify public DNS resolution, routing, TLS and service identity before deployment.

## Isolation
Keep all new Edge TTS app source under edge_tts/. Existing main index, image-contract, GPU branches, deployment workflows, Salad container, and existing web control are unchanged. Edge TTS does not publish or switch a GPU image. No new Salad container or GPU control. Any VPS routing/service changes require separate deployment verification and must respect docs/SHARED_SALAD_ARCHITECTURE.md.

This commit records the project folder and approved scope only; it does not implement or deploy the web application.

## Initial access policy
User requested direct opening without username/password for now. No login page. Until authentication is added, anyone able to reach the public service may access shared history and submit jobs; keep sensitive scripts out of it. Apply server-side rate limits, request size limits, bounded job concurrency and storage quotas. Do not expose unrelated VPS files or services. No public deployment performed by this documentation change.

## Deployed foundation (compatibility snapshot)
The initial runnable web workspace now provides the script editor, voice catalog and filters, speed/pitch/volume, health endpoint, and immediate MP3 generation/playback/download. The foundation was deployed from commit 6910ccc5344ecfbec1a8cde9b1c65e58bd9282ce and verified via loopback generation and public HTTPS health/UI. Its app.py and index.html are compatibility entrypoints for that deployment, not the advanced application. The separate main implementation uses edge_tts.run and edge_tts/web/; see ENGINE.md, BACKEND.md and deploy/README.md. Its persistent job engine, history, favorites, previews, restart recovery and share links require separate integration and deployment verification. Development uses one worker and a conservative three simultaneous synthesis streams within one request; this is not a validated production concurrency target.

### Foundation-only local development (Python 3.10+, FFmpeg on PATH)
```sh
cd edge_tts
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python -m uvicorn app:app --host 127.0.0.1 --port 18875 --workers 1
```
Open http://127.0.0.1:18875. The port is a proposed local development port, not an approved VPS allocation. The live catalog and generation require network access to the Edge service. Before public exposure, validate upstream connectivity and usage terms, request body limits, abuse controls, storage quotas, timeout policy, service isolation, DNS and TLS. This foundation is not yet production-ready.
