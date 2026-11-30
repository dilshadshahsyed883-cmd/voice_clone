# Standalone OmniVoice web (initial integration)

Source: vps1-deploy-control commit a3dae52409c3d7a956cd37cfaf91139bdd078e68, apps/voice-studio/part01. The API, dispatcher, spooler and ownership context are imported from that revision. No GPU model or engine rebuild is required for this initial source work.

Private single-operator preview, not a production release. Run from this directory with an isolated Python environment. Set OMNI_WEB_USER, OMNI_WEB_PASSWORD (at least 20 characters), OMNI_WEB_ORIGIN, VOICE_CLONE_ROOT, OMNIVOICE_SALAD_KEY_FILE, OMNIVOICE_API_TOKEN_FILE; do not share original Voice Studio paths. Configure KOKORA_RCLONE_CONFIG, KOKORA_DRIVE_REMOTE, KOKORA_DRIVE_ROOT (dedicated output root). FFmpeg, ffprobe and rclone are host prerequisites. Run web on loopback only, behind HTTPS. Dispatcher and spooler must receive the same isolated environment; do not run a second dispatcher for the same database. Keep worker secrets out of git. Do not deploy before security and queue tests, real worker qualification and delivery verification.

Start from this directory: uvicorn app:app --host 127.0.0.1 --port 18877. Dispatcher: python voice_clone_dispatcher.py. Spooler: python voice_clone_drive_spooler.py. Port 18877 is reserved according to the VPS infrastructure report dated 2026-11-30. DNS, Nginx and TLS are reported ready; do not recreate them. Existing Edge TTS untouched.

Remaining: verify systemd service paths/user against the provisioned host, voice design runtime testing, active remote cancellation (runtime API missing), Drive folder browser, Salad automatic lifecycle, runtime smoke and production cutover. No live changes authorized by this draft commit.

See deploy/README.md for the offline deployment contract. The source-only CI does not SSH, deploy, or build a GPU image.

Queue actions: pause/resume/cancel waiting jobs, retry failed/cancelled generation and retry failed Drive delivery. Active remote jobs cannot be cancelled safely by the current runtime. No regeneration occurs when retrying delivery.

Independent single-operator login uses host-only secure HttpOnly session cookies, 12-hour expiration, server-side token hashes, logout revocation, same-origin checks and throttling. Credentials remain environment-provisioned; no registration or multi-user role system is included.
