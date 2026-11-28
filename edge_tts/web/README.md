# Edge TTS browser workspace

Static HTML/CSS/JavaScript implementation of the approved UI. No login, no mock voice catalog, no fake completed jobs, and no browser speech synthesis. Serve index.html at / and style.css/app.js under /static/ with a same-origin backend. The engine is already in edge_tts; HTTP routes, job worker and storage must be implemented in the next stage. Until then the UI displays backend unavailable and disables Generate.

## API contract for backend integration

All JSON endpoints return application/json; errors use {"detail":"message"}, 204 accepted for mutation endpoints that have no response. IDs are opaque strings. No user-supplied filesystem paths.

- GET /api/voices -> {"voices":[{"id":"en-US-...Neural","name":"...","locale":"en-US","language":"English","country":"United States","gender":"Female"}]}. Actual catalog from VoiceCatalog.
- GET /api/voices/{id}/preview -> cached/generated playable MP3 with content-type audio/mpeg. Use short locale-appropriate sample; global upstream rate/concurrency limits.
- GET /api/preferences -> {"voice_id":"","favorites":[],"filters":{"gender":"","language":"","country":""},"only_favorites":false}. PUT same schema persists validated settings. V1 preferences are shared without login.
- POST /api/jobs body {"script":"...","voice_id":"...","request_id":"UUID"} -> {"id":"...","status":"queued"}. Atomically deduplicate request_id (same payload), reject conflicts. Validate script length and voice. The client preserves editor on failure and reuses request_id for retry with same payload.
- GET /api/jobs?page=1&page_size=20 -> {"items":[{"id":"...","title":"...","voice_id":"...","voice_name":"...","status":"queued|processing|completed|failed|cancelled|paused","created_at":"ISO-8601 UTC","duration_seconds":0,"completed_chunks":0,"total_chunks":0,"error":""}],"page":1,"pages":1}. Latest first; clamp page to valid range. Do not include full script in summaries.
- GET /api/jobs/{id} -> same fields plus script; restore never submits automatically.
- PATCH /api/jobs/{id} {"title":"..."} -> rename completed title/download filename only.
- DELETE /api/jobs/{id} -> atomically delete non-active job and corresponding files, revoke shares; reject active jobs.
- POST /api/jobs/{id}/retry -> resume failed job with same immutable settings/cache, reject active jobs.
- GET /api/jobs/{id}/audio -> MP3 with Range support, inline playback; completed files only.
- GET /api/jobs/{id}/download -> MP3 with safe Content-Disposition attachment filename.
- POST /api/jobs/{id}/share -> {"url":"https://edge.scenebuilder.online/s/opaque-token"}; reuse existing active link or create revocable random token; DELETE same endpoint revokes link. Shared audio only.
- POST /api/jobs/bulk-delete {"ids":["..."]} -> validate entire selection, delete all eligible records/files and shares; reject invalid/active IDs.
- POST /api/jobs/bulk-download {"ids":["..."]} -> ZIP of completed MP3s with safe unique filenames; bounded total size and item count.

Frontend selection is per page, 20 records per page. History polling only while History is visible and browser foregrounded; skip open action dialogs/menus. Real audio player uses native HTMLAudioElement, no simulated waveform or completion. Theme is browser-local; preferences/favorites/history are server-persisted when backend is connected.

## Verification
Run node --check edge_tts/web/app.js; serve static files and exercise UI at desktop and mobile widths. For integrated testing, use actual backend catalog and short/long narration, retry, refresh, download, rename/delete, selection, sharing/revocation and accessibility. No live browser/backend verification is claimed by this source-only stage.

Direct public access is intentionally requested for V1. Before deployment enforce request quotas, bounded queue/storage, rate limits, same-origin mutation protections and safe file handling. Public visitors may see shared history and modify jobs; do not put sensitive scripts in the public service.
