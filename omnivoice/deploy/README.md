# Deployment contract — offline preparation only

Target: https://omni.scenebuilder.online, upstream 127.0.0.1:18877. Infrastructure is reported ready; do not modify DNS, Nginx, certificates, firewall, or reboot the VPS.

The exact provisioned user and release/data directories were not provided. The unit templates deliberately use @SERVICE_USER@, @APP_DIR@ and @ENV_FILE@ placeholders. Resolve these against the host inventory before installing any unit. APP_DIR must be the deployed omnivoice directory and contain .venv. Use one dedicated, non-root operator account. Set file ownership and mode 0600 for secrets and environment, and keep storage and rclone output roots separate from Edge TTS and legacy Voice Studio.

Required units: omnivoice-web, omnivoice-dispatcher, omnivoice-drive. Enable them only after a verified release. The dispatcher and drive spooler share the web database but never the legacy database. The dispatcher is deliberately restricted to OmniVoice. Do not start any second dispatcher for the same queue.

Release gates: source CI, authenticated health/API smoke, real GPU generation, verified TXT/WAV delivery, isolation, independent login runtime verification, worker lifecycle and queue controls. Opt-in auto-start is implemented; automatic stop remains gated. No host command is part of this change.

Auto-start requires a dedicated group, one replica, Salad autostart disabled, exact digest-pinned image, configured worker endpoint and management key. Start intent persists before POST; rejected or uncertain starts are not blindly repeated. Inspect the group and reconcile intent before retrying. Running clears previous intent. Verify the actual Salad group image field before enabling. No automatic stop is issued: the current runtime has no authoritative global active-job/voice-design count. Local queue emptiness alone is insufficient.

Drive folder browser lists only the signed-in owner's existing one-level output folders; manual names and automatic destinations remain available. Dispatcher and spooler hold independent filesystem locks. Interrupted generation is marked failed for operator reconciliation rather than silently duplicated. Interrupted Drive transfers are rechecked by remote hash before retry. Live delivery and GPU validation remain mandatory.
