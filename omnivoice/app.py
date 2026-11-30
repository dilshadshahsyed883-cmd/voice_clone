"""Standalone private OmniVoice control plane; no other TTS engines exposed."""
import os
import re
import base64
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.routing import APIRoute

# Never use the original Voice Studio's storage or token paths.
for key, default in {
    "VOICE_CLONE_ROOT": "/var/lib/omnivoice-web/data",
    "OMNIVOICE_SALAD_KEY_FILE": "/var/lib/omnivoice-web/secrets/salad_key",
    "OMNIVOICE_API_TOKEN_FILE": "/var/lib/omnivoice-web/secrets/runtime_token",
    "VOICE_CLONE_WORKER_TOKEN_FILE": "/var/lib/omnivoice-web/secrets/legacy_disabled",
    "VOICE_CLONE_WORKER_URL": "",
}.items():
    os.environ.setdefault(key, default)
import voice_clone_api as vc
from voice_tenant import set_identity, reset_identity

@asynccontextmanager
async def lifespan(app):
    username = os.environ.get("OMNI_WEB_USER", "")
    password = os.environ.get("OMNI_WEB_PASSWORD", "")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,40}", username) or len(password) < 20:
        raise RuntimeError("Set independent OmniVoice credentials (password >=20 characters)")
    vc.init_storage()
    yield

app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

@app.middleware("http")
async def authenticate(request: Request, call_next):
    if request.url.path == "/healthz":
        return await call_next(request)
    try:
        scheme, encoded = request.headers.get("authorization", "").split(" ", 1)
        user, password = base64.b64decode(encoded, validate=True).decode().split(":", 1)
        valid = (scheme.lower() == "basic"
                 and secrets.compare_digest(user.encode(), os.environ["OMNI_WEB_USER"].encode())
                 and secrets.compare_digest(password.encode(), os.environ["OMNI_WEB_PASSWORD"].encode()))
    except (ValueError, KeyError, UnicodeError):
        valid = False
    if not valid:
        return JSONResponse({"detail":"Authentication required"}, 401, headers={"WWW-Authenticate":'Basic realm="OmniVoice", charset="UTF-8"'})
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        if request.headers.get("x-omni-request") != "1" or request.headers.get("origin") != os.environ.get("OMNI_WEB_ORIGIN", "https://omni.scenebuilder.online"):
            return JSONResponse({"detail":"Cross-origin mutation rejected"}, 403)
    tokens = set_identity(user, True)
    try:
        response = await call_next(request)
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        return response
    finally:
        reset_identity(tokens)

@app.get("/healthz")
def health():
    return {"ok": True, "service": "omnivoice-web"}

@app.get("/", response_class=HTMLResponse)
def home():
    return Path(__file__).with_name("index.html").read_text("utf-8")

# Reuse the proven route implementations, but do not register the legacy
# worker or other engine submission endpoints.
allowed = {"/tts/api/clone/profiles", "/tts/api/clone/profiles/{profile_id}",
           "/tts/api/clone/jobs", "/tts/api/clone/jobs/{job_id}",
           "/tts/clone/audio/{filename}",
           "/tts/api/clone/batches/{batch_id}/pause", "/tts/api/clone/batches/{batch_id}/resume",
           "/tts/api/clone/batches/{batch_id}/skip"}
for route in vc.router.routes:
    if isinstance(route, APIRoute) and (route.path.startswith("/tts/api/clone/omnivoice/") or route.path in allowed):
        if route.path == "/tts/api/clone/profiles" and "POST" in route.methods:
            continue
        app.router.routes.append(route)

@app.post("/tts/api/clone/profiles")
def profile(payload: vc.CloneProfileCreate):
    return vc.create_profile(payload.model_copy(update={"engine_pref":"omnivoice"}))

def omni_payload(payload):
    if vc._language_base(payload.language) not in vc.OMNIVOICE_LANGUAGES:
        raise HTTPException(400, "Select a supported OmniVoice language")
    return payload.model_copy(update={"engine":"omnivoice", "preset":"narration"})

@app.post("/tts/api/clone/generate")
def generate(payload: vc.CloneGenerateRequest):
    return vc.queue_clone(omni_payload(payload))

@app.post("/tts/api/clone/batch")
def batch(payload: vc.CloneBatchRequest):
    return vc.queue_clone_batch(omni_payload(payload))

@app.post("/tts/api/clone/jobs/{job_id}/{action}")
def queue_action(job_id: str, action: str):
    """Serialize queue mutations against dispatcher and Drive claims."""
    if action not in {"pause", "resume", "cancel", "retry", "retry-delivery"}:
        raise HTTPException(404, "Unknown queue action")
    from voice_tenant import owner
    with vc.db() as con:
        con.execute("BEGIN IMMEDIATE")
        job = con.execute("SELECT * FROM jobs WHERE job_id=? AND owner_username=? AND engine='omnivoice'", (job_id, owner())).fetchone()
        if not job:
            raise HTTPException(404, "Job not found")
        status, delivery = job["status"], job["delivery_status"]
        if action in {"pause", "resume", "cancel"}:
            if status != "waiting_worker":
                raise HTTPException(409, "Only waiting jobs can be paused, resumed or cancelled")
            if action == "cancel":
                con.execute("UPDATE jobs SET status='cancelled', finished_at=?, queue_paused=0, delivery_status='not_applicable' WHERE job_id=?", (vc.utc_now(), job_id))
            else:
                con.execute("UPDATE jobs SET queue_paused=? WHERE job_id=?", (int(action == "pause"), job_id))
        elif action == "retry":
            if status not in {"failed", "cancelled"} or job["audio_file"] or job["drive_remote"] or job["drive_text_remote"]:
                raise HTTPException(409, "Only failed or cancelled, undelivered jobs can be regenerated")
            if not job["text_file"] or not job["text"]:
                raise HTTPException(409, "Original narration is unavailable")
            con.execute("UPDATE jobs SET status='waiting_worker', started_at=NULL, finished_at=NULL, error='', queue_paused=0, queue_order_at=?, retries=retries+1, delivery_status='waiting_generation' WHERE job_id=?", (vc.utc_now(), job_id))
        else:
            if status != "completed" or delivery != "upload_failed":
                raise HTTPException(409, "Only failed Drive delivery can be retried")
            con.execute("UPDATE jobs SET delivery_status='pending', delivery_next_retry=0, drive_error='' WHERE job_id=?", (job_id,))
    return {"ok": True, "job_id": job_id, "action": action}
