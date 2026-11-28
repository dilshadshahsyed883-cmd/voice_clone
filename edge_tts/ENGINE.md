# Engine stage

Source: Rajudesktop main commit 3629ca645ec70abb1ce8f4ca18b0b6afc79a38b8, edge_voice_studio/core.py and engine.py. Reused script splitting, streaming synthesis, MP3 concat and ordered rolling chunk scheduling. New runtime has no Windows GUI, SRT or GPU dependency.

Install on Linux (Python 3.11 recommended): `python -m pip install -r edge_tts/requirements.txt`. FFmpeg executable preferred; imageio-ffmpeg is fallback. From repo root: `python -m unittest discover -s edge_tts/tests -v`.

API: VoiceCatalog.list(), filters(), require(); render_job() accepts a stable job ID and immutable settings, output/cache roots, progress and stop callbacks; generate_preview() synthesizes at most 480 characters. Job owner must prevent concurrent execution of the same ID, persist jobs and enforce global concurrency and quotas. A retry must keep the original script and settings. Cache validates nonempty MP3 and positive duration; final audio is staged then atomically published. Cache retention and access protection belong to backend integration. Parallel default 10 matches the desktop source; real upstream throttling must be tested on VPS before choosing operational limits. No network calls on module import.

Unit tests use injected fake synthesis and merging; they do not prove live Edge service or FFmpeg compatibility. No web endpoints, DB integration, deployment or live generation in this engine stage. Existing Salad deployment contract unchanged.
