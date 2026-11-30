# OmniVoice standalone

Local WAV downloads and optional Groq BYOK timestamp JSON, matching the Edge TTS transcription model and format. Google Drive is out of scope. Deploy web, dispatcher and Groq transcription services only. Existing Edge TTS remains untouched. Production queue supports restore, rename, playback, individual and selected ZIP download, bulk deletion, waiting pause/resume, failed retry and deletion of non-active jobs. Active remote cancellation is unavailable in the existing runtime; auto-stop is opt-in for a verified exclusively dedicated manually started worker. See deploy/README.md.

Edge-style full-screen workspace: left Production, Voice Profiles and GPU Config navigation, Settings/History in Production, persistent theme, and voice clone only. Reference transcription requires permission and optional configured Groq key; existing saved profiles remain intact. Voice Design endpoints are no longer exposed.
