# OmniVoice standalone

Local WAV downloads and optional Groq BYOK timestamp JSON, matching the Edge TTS transcription model and format. Google Drive is out of scope. Deploy web, dispatcher and Groq transcription services only. Existing Edge TTS remains untouched. Production queue supports restore, rename, playback, individual and selected ZIP download, bulk deletion, waiting pause/resume, failed retry and deletion of non-active jobs. Active remote cancellation is unavailable in the existing runtime; auto-stop remains disabled pending authenticated drain support. See deploy/README.md.
