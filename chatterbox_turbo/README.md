# Chatterbox Turbo self-contained GPU candidate

All runtime dependencies, CUDA 12.4 / PyTorch 2.6 GPU wheels, FFmpeg, Chatterbox TTS 0.1.7 and the complete pinned ResembleAI/chatterbox-turbo model snapshot are installed in the image at build time. Both S3Gen checkpoints, voice encoder, T3 weights, built-in conditioning and tokenizer assets are included. No model download or pip installation at startup. The image build validates files, imports, tokenizer and CPU model loading without network. The actual GPU startup test generates and validates audio before readiness.

Build on main automatically for changes to this folder/workflow, or run the dedicated GHCR workflow manually. Immutable SHA-tagged image; no deployment or OmniVoice rebuild. Model bytes and installed Python dependency inventory are in the image.

Local build:
```sh
docker build -t chatterbox-turbo:dev chatterbox_turbo
docker run --rm --gpus all -p 8000:8000 --env CHATTERBOX_API_TOKEN chatterbox-turbo:dev
```

Set a dedicated random token in the environment first. RTX 3060 12 GB is the target for real GPU qualification, not a verified minimum. API: /health, /ready, authenticated /v1/jobs and /v1/jobs/{id}/audio. English clone requests accept text up to 350 characters, authorized reference WAV longer than 5 seconds and no longer than 30 seconds, and speed. Watermark remains enabled. Caller handles long-form chunking. In-process queue is not durable. Web dispatcher, remote voice profiles and lifecycle integration remain separate gates. Do not deploy without real GPU clone qualification.
