# Chatterbox Flash GPU candidate

Separate from the stable Turbo worker. Uses official MIT-licensed upstream commit 74e05baa8ce574bf2cc571702391a21f1b0d48c5 and embedded model revision 4385507288b8197e6dab8b4e6b1603328d549d9d. The upstream CUDA torch SDPA graph backend, BF16 on supported GPUs (FP16 otherwise), reference conditioning reuse and per-chunk timing are enabled. The original image used only SDPA; the batch candidate below additionally includes optional FlashInfer. No model patches.

Salad: port 8000; same CHATTERBOX_API_TOKEN secret (20+ chars) and authenticated gateway, single replica. /healthz and /readyz identify engine chatterbox, variant flash. POST /v1/jobs, GET /v1/jobs/{id}, GET /v1/jobs/{id}/audio retain the asynchronous Turbo payload contract. Only one inference lane, English, reference WAV >5 and <=30 sec, up to 350 characters. Runtime startup requires successful CUDA warmup. No network model downloads. The website accepts both official variants; batch capability is negotiated separately. No changes to deployed Turbo configuration.

Run logs contain FLASH_METRICS (conditioning, inference, conversion, total, speed). Benchmark with the same consenting reference and script as Turbo; verify speech quality and long narration. Upstream defaults used; no promised speed.

## Batch candidate

Default: CHATTERBOX_FLASH_BATCH_SIZE=2, CHATTERBOX_FLASH_ENGINE=torch. Supported sizes: 1, 2, 4, 8. Set CHATTERBOX_FLASH_ENGINE=flashinfer to qualify upstream FlashInfer 0.6.11.post3 (CUDA toolkit included for JIT; first startup may be slower and kernel download requirements are not yet qualified). The same image supports SDPA as the proven fallback by changing the environment explicitly. No decoding quality parameters changed. /readyz advertises backend and versioned batch capability. /v1/batches accepts ordered texts with one reference, generates a native batch, and returns a single atomically written WAV in input order using existing job status and audio routes. Old workers continue single-chunk dispatch. Compare speed and quality with batch=1,2,4,8 on same reference/script, watch FLASH_METRICS; larger batches may OOM on 12GB GPUs. Do not switch production until tested.

## Runtime inference settings

VPS stores backend and batch size; new narration jobs snapshot these values. Runtime-capable workers advertise inference_api=1. Each request carries backend and ordered texts; no process-global backend mutation during inference. Legacy workers retain existing behavior; explicit benchmarks require a runtime-capable image. Benchmark jobs are normal queue jobs and report end-to-end throughput, inference time and peak PyTorch reserved VRAM, and retain separate WAVs for listening. GPU-less CI checks FlashInfer package metadata; actual imports and kernels require GPU validation. FlashInfer cold compilation and large batches remain subject to live testing.
