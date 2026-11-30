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
           "/tts/clone/audio/{filename}"}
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
