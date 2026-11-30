# Chatterbox Flash GPU candidate

Separate from the stable Turbo worker. Uses official MIT-licensed upstream commit 74e05baa8ce574bf2cc571702391a21f1b0d48c5 and embedded model revision 4385507288b8197e6dab8b4e6b1603328d549d9d. The upstream CUDA torch SDPA graph backend, BF16 on supported GPUs (FP16 otherwise), reference conditioning reuse and per-chunk timing are enabled. FlashInfer is not included in this initial image; no proprietary kernels or model patches.

Salad: port 8000; same CHATTERBOX_API_TOKEN secret (20+ chars) and authenticated gateway, single replica. /healthz and /readyz identify engine chatterbox, variant flash. POST /v1/jobs, GET /v1/jobs/{id}, GET /v1/jobs/{id}/audio retain the asynchronous Turbo payload contract. Only one inference lane, English, reference WAV >5 and <=30 sec, up to 350 characters. Runtime startup requires successful CUDA warmup. No network model downloads. Existing production website checks variant turbo; Flash remains a separate qualification candidate until a live speed and voice-quality comparison is approved. No changes to deployed Turbo configuration.

Run logs contain FLASH_METRICS (conditioning, inference, conversion, total, speed). Benchmark with the same consenting reference and script as Turbo; verify speech quality and long narration. Upstream defaults used; no promised speed.
