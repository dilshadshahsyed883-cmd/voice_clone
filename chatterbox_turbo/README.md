# Chatterbox Turbo GPU worker — initial setup

English-only independent runtime in the main branch. Uses Resemble AI Chatterbox Turbo, package 0.1.7, CUDA 12.4 / PyTorch 2.6 and build-time model snapshot. No OmniVoice files, endpoints, secrets, or deployment are modified.

Build locally from repository root:
```sh
docker build -t chatterbox-turbo:dev chatterbox_turbo
docker run --rm --gpus all -p 8000:8000 --env CHATTERBOX_API_TOKEN chatterbox-turbo:dev
```
Set a dedicated random token in the calling environment before running. Target RTX 3060 12 GB for qualification, not a certified minimum. The image is not published or GPU-qualified yet. Use a dedicated worker configuration only after testing.

Worker: GET /health, GET /ready, authenticated POST /v1/jobs, GET /v1/jobs/{id}, GET /v1/jobs/{id}/audio. Requests accept English text up to 350 characters, a base64 WAV reference and speed. Caller must chunk long narration and merge WAV output. Reference audio must be authorized by its owner. Upstream watermarks remain enabled.

Initial queue is in-process and not durable; remote voice profiles, restart recovery, startup real inference smoke, immutable GHCR workflow and VPS dispatcher/lifecycle integration are follow-up gates, not implemented here. Do not switch production traffic before those gates and a genuine GPU clone test pass. Existing main index image contract remains unchanged pending deliberate dual-worker contract revision.
