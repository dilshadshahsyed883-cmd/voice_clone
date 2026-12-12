# Voice Clone

**A multi-engine voice synthesis workspace with separate web applications and independently managed GPU runtimes.**

This repository consolidates Edge TTS, OmniVoice and Chatterbox Turbo components. They are separate applications/runtimes with independent dependencies, model assets, API contracts and release gates—not one interchangeable voice engine.

## Architecture at a glance

| Component | Purpose | Current boundary |
| --- | --- | --- |
| [edge_tts/](edge_tts/) | Edge TTS web studio, synthesis engine, job/history and account-related modules | The lightweight web foundation and the advanced engine have separate integration and deployment verification; see the [Edge TTS guide](edge_tts/README.md). |
| [omnivoice/](omnivoice/) | Standalone OmniVoice web control, production queue, voice profiles and optional Groq BYOK transcription | Web/dispatcher/transcription services are separate from the GPU image; Google Drive is out of scope. |
| [omnivoice_gpu/](omnivoice_gpu/) | Self-contained GPU runtime for multilingual OmniVoice voice cloning and TTS | Versioned image candidates do not automatically change the live worker; real GPU inference is a separate acceptance gate. |
| [chatterbox_turbo/](chatterbox_turbo/) | Self-contained Chatterbox Turbo GPU candidate | Candidate only; real GPU clone qualification and explicit deployment approval are required before use as a production worker. |
| [deployment/](deployment/) | Shared deployment/image contract | Defines expected component boundaries; does not prove a live deployment. |
| [scripts/](scripts/) | Read-only Salad image resolver | Resolves expected immutable image references; it does not publish or deploy images. |
| [docs/](docs/) | Architecture and release-boundary documentation | Start with the [shared Salad architecture](docs/SHARED_SALAD_ARCHITECTURE.md). |

## How the components fit together

- **Edge TTS** is a separate web synthesis application. Its documented workspace includes a script editor and dynamic voice catalogue; the advanced persistent job engine, history, favorites, previews, restart recovery and share links have their own integration and deployment verification requirements.
- **OmniVoice Web** provides the standalone control interface and production queue. Its documented workflow supports local WAV output and optional Groq BYOK timestamp JSON. Google Drive integration is not part of this application.
- **OmniVoice GPU** is the remote model runtime. It has durable job recovery and resource telemetry, but CPU-only tests do not establish CUDA readiness or real inference quality.
- **Chatterbox Turbo** is an independent GPU candidate with its model/dependencies packaged into the image. Its in-process queue is not durable, watermarking remains enabled, and caller-side long-form chunking is expected.

## Build, publish and deployment boundaries

The GPU workflows use independent build contexts and immutable SHA-based image tags. Publishing an image is not the same as deploying it or replacing an existing Salad worker.

- Do not use a floating :latest tag as release evidence.
- A successful image build or CPU import check does not prove real GPU inference.
- OmniVoice and Chatterbox candidates must be qualified against their own API and audio-output contracts.
- Existing stable deployment slots must remain unchanged unless a separate deployment is explicitly approved.
- No workflow in this repository should be treated as authorization to modify Salad, a VPS, secrets or existing containers.
- Preserve the previous verified image digest for rollback.

See [shared architecture and deployment gates](docs/SHARED_SALAD_ARCHITECTURE.md) before changing workflows or image references.

## Local development

There is no single root-level install command. Work inside the component directory you are changing and follow its README:

- [Edge TTS setup and status](edge_tts/README.md)
- [OmniVoice web control](omnivoice/README.md)
- [OmniVoice GPU runtime](omnivoice_gpu/README.md)
- [Chatterbox Turbo candidate](chatterbox_turbo/README.md)

The GPU directories have their own Dockerfiles, requirements, model manifests and tests. Do not install their dependencies into another component's environment or assume that a local CPU test is equivalent to a GPU worker test.

## API keys, media and voice consent

- Keep API tokens, Groq keys, Salad credentials, environment files and private deployment configuration out of Git.
- Store secrets only through the documented private runtime/configuration mechanisms; never print or commit secret values.
- Use reference recordings only when you have the right to use them and the speaker has given appropriate permission for voice cloning.
- Keep uploaded reference audio and generated output within the intended component's storage boundary.
- Do not assume that public access to a model or repository grants commercial-use rights. Check model, code, voice and dataset licences independently.

## Licensing

Licensing is component- and model-specific. Review each component's notices, pinned model manifests and upstream terms before redistribution or commercial use. This root README does not grant one blanket licence over all code, weights, model assets or generated voices.
