"""Isolated Chatterbox Flash candidate; existing authenticated asynchronous WAV API."""
import asyncio
import base64
import binascii
import io
import hashlib
import subprocess
import logging
import os
import secrets
import tempfile
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import numpy as np
import soundfile as sf
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

ROOT = Path(os.getenv("CHATTERBOX_DATA_DIR", "/tmp/chatterbox-flash"))
MODEL_DIR = os.getenv("CHATTERBOX_MODEL_DIR", "/opt/models/chatterbox-flash")
TOKEN = os.getenv("CHATTERBOX_API_TOKEN", "")
model = None
ready = False
startup_error = None
logger = logging.getLogger(__name__)
jobs = {}
tasks = set()
lane = asyncio.Lock()
MAX_JOBS = 512
last_reference_sha = None
BACKEND = "torch"
TTL = 3600

def authorize(authorization: str = Header(default="")):
    if not TOKEN or not secrets.compare_digest(authorization, "Bearer " + TOKEN):
        raise HTTPException(401, "Unauthorized")

def load():
    import torch
    from chatterbox_flash import ChatterboxFlashTTS
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA required")
    from model_assets import verify
    verify()
    dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
    m = ChatterboxFlashTTS.from_local(MODEL_DIR, device="cuda", dtype=dtype)
    # Warm the official CUDA SDPA graph using synthetic speech; no user profile or online download.
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        ref = Path(tmp) / "warmup.wav"
        subprocess.run(["espeak-ng", "-s", "145", "-w", str(ref),
                        "This is a synthetic speech sample for checking the local voice generation worker. The model must produce clear and usable audio before accepting jobs."],
                       check=True, timeout=30)
        with torch.inference_mode():
            wav = m.generate("This is the Chatterbox Flash GPU startup verification.", audio_prompt_path=str(ref), backend=BACKEND, use_cuda_graph=True)
        torch.cuda.synchronize()
    if wav.numel() == 0 or not torch.isfinite(wav).all() or not torch.any(wav):
        raise RuntimeError("GPU startup audio failed validation")
    print("FLASH_GPU_READY", torch.cuda.get_device_name(), str(dtype), BACKEND, flush=True)
    return m

@asynccontextmanager
async def lifespan(app):
    global model, ready
    if len(TOKEN) < 20:
        raise RuntimeError("Configure a dedicated CHATTERBOX_API_TOKEN (20+ characters)")
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    async def initialize():
        global model, ready, startup_error
        try:
            model = await asyncio.to_thread(load)
            ready = True
        except Exception:
            logger.exception("GPU startup failed")
            startup_error = "GPU startup verification failed"
    startup = asyncio.create_task(initialize())
    try:
        yield
    finally:
        await asyncio.gather(startup, *tasks, return_exceptions=True)
        ready = False

app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

class Job(BaseModel):
    text: str = Field(min_length=1, max_length=350)
    language: Literal["en"] = "en"
    mode: Literal["clone"] = "clone"
    ref_audio_b64: str = Field(min_length=1, max_length=16_777_216)
    speed: float = Field(default=1.0, ge=0.7, le=1.3)

@app.get("/health")
@app.get("/healthz")
def health():
    return {"ok": True, "ready": ready, "engine": "chatterbox", "variant": "flash", "error": startup_error}

@app.get("/ready")
@app.get("/readyz")
def readiness():
    return JSONResponse(health(), status_code=200 if ready else 503)

def validate_audio(encoded):
    try:
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) > 12 * 1024 * 1024:
            raise ValueError()
        info = sf.info(io.BytesIO(raw))
        if info.format != "WAV" or not 1 <= info.channels <= 2 or not 8000 <= info.samplerate <= 48000 or not 5 < info.duration <= 30:
            raise ValueError()
        return raw
    except (ValueError, binascii.Error, RuntimeError):
        raise HTTPException(422, "Use a valid over 5 and up to 30 second WAV reference, maximum 12 MB") from None

def synthesize(text, raw, output, speed):
    global last_reference_sha
    import torch
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        ref = Path(tmp) / "ref.wav"
        sha = hashlib.sha256(raw).hexdigest()
        started = time.monotonic()
        with torch.inference_mode():
            if last_reference_sha != sha:
                last_reference_sha = None
                ref.write_bytes(raw)
                model.prepare_conditionals(ref)
                last_reference_sha = sha
            torch.cuda.synchronize()
            conditioned = time.monotonic()
            wav = model.generate(text, backend=BACKEND, use_cuda_graph=True)
            torch.cuda.synchronize()
            inferred = time.monotonic()
        samples = wav.detach().cpu().numpy().reshape(-1)
        if not samples.size or not np.isfinite(samples).all() or not np.any(samples):
            raise RuntimeError("Invalid generated audio")
        source = Path(tmp) / "generated.wav"
        sf.write(source, samples, model.sr, subtype="PCM_16")
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(source),
                        "-af", f"atempo={speed}", "-c:a", "pcm_s16le", str(output)],
                       check=True, timeout=120, capture_output=True)
        info = sf.info(output)
        if info.frames <= 0:
            raise RuntimeError("Empty output")
        total = time.monotonic() - started
        duration = info.duration
        print(f"FLASH_METRICS audio_s={duration:.3f} conditioning_s={conditioned-started:.3f} inference_s={inferred-conditioned:.3f} conversion_s={time.monotonic()-inferred:.3f} total_s={total:.3f} speed_x={duration/max(total,1e-6):.3f}", flush=True)

def prune():
    now = time.time()
    for key, item in list(jobs.items()):
        if item["state"] in {"completed", "failed"} and now - item["finished"] > TTL:
            (ROOT / (key + ".wav")).unlink(missing_ok=True)
            del jobs[key]

async def run_job(key, payload, raw):
    async with lane:
        item = jobs[key]
        item["state"] = "running"
        out = ROOT / (key + ".wav")
        try:
            await asyncio.to_thread(synthesize, payload.text, raw, out, payload.speed)
            item["state"] = "completed"
        except Exception:
            out.unlink(missing_ok=True)
            item.update(state="failed", error="GPU generation failed")
        finally:
            item["finished"] = time.time()

@app.post("/v1/jobs", status_code=202, dependencies=[Depends(authorize)])
async def submit(payload: Job):
    if not ready:
        raise HTTPException(503, "Model not ready")
    prune()
    if len(jobs) >= MAX_JOBS:
        raise HTTPException(429, "Worker queue is full")
    raw = validate_audio(payload.ref_audio_b64)
    key = uuid.uuid4().hex
    jobs[key] = {"job_id": key, "state": "queued"}
    task = asyncio.create_task(run_job(key, payload, raw))
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    return jobs[key]

@app.get("/v1/jobs/{job_id}", dependencies=[Depends(authorize)])
async def status(job_id: str):
    if job_id not in jobs:
        raise HTTPException(404, "Unknown job")
    return jobs[job_id]

@app.get("/v1/jobs/{job_id}/audio", dependencies=[Depends(authorize)])
async def audio(job_id: str):
    if job_id not in jobs or jobs[job_id]["state"] != "completed":
        raise HTTPException(404, "Audio not ready")
    return FileResponse(ROOT / (job_id + ".wav"), media_type="audio/wav")
