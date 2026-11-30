# Voice Clone main-branch architecture

All source is consolidated on main: edge_tts/ (Edge web), omnivoice/ (web control), omnivoice_gpu/ (OmniVoice image), chatterbox_turbo/ (candidate image). GPU workflows use independent contexts and immutable SHA tags, manual dispatch on main only. Neither workflow updates Salad, VPS, secrets, or existing images automatically. No :latest tag is written.

Existing stable deployment slots remain unchanged. The staged dual-worker configuration is not authorization to create or switch containers. Chatterbox is a candidate, not production-ready. Complete build, API compatibility, real GPU inference and explicit deployment approval first. Keep the previous verified digest for rollback.

Read-only resolver:
```bash
python scripts/resolve_salad_image.py --validate --branch main
python scripts/resolve_salad_image.py --branch main --engine omnivoice-profiles --sha FULL_SHA
python scripts/resolve_salad_image.py --branch main --engine chatterbox-turbo --sha FULL_SHA
```
Resolved tags are expected names, not evidence of publication or readiness.
