"""Standalone private OmniVoice control plane; no other TTS engines exposed."""
import os
import re
import hashlib
import time
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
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
    with vc.db() as con:
        con.execute('CREATE TABLE IF NOT EXISTS omni_web_sessions (token_hash TEXT PRIMARY KEY, username TEXT NOT NULL, expires_at INTEGER NOT NULL)')
        con.execute('CREATE TABLE IF NOT EXISTS omni_login_limit (id INTEGER PRIMARY KEY CHECK(id=1), failures INTEGER NOT NULL, window_start INTEGER NOT NULL)')
        con.execute('DELETE FROM omni_web_sessions WHERE expires_at<=?', (int(time.time()),))
    yield

app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

COOKIE = "__Host-omnivoice_session"
SESSION_SECONDS = 12 * 3600
LOGIN_WINDOW = 300
MAX_FAILURES = 8

def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()

def same_origin(request):
    return (request.headers.get("x-omni-request") == "1"
            and request.headers.get("origin") == os.environ.get("OMNI_WEB_ORIGIN", "https://omni.scenebuilder.online"))

def secure_response(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response

def session_user(request):
    token = request.cookies.get(COOKIE, "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return None
    with vc.db() as con:
        row = con.execute("SELECT username FROM omni_web_sessions WHERE token_hash=? AND expires_at>?", (digest(token), int(time.time()))).fetchone()
    return row["username"] if row and row["username"] == os.environ.get("OMNI_WEB_USER") else None

@app.middleware("http")
async def authenticate(request: Request, call_next):
    if request.url.path == "/healthz":
        return await call_next(request)
    if request.method not in {"GET", "HEAD", "OPTIONS"} and not same_origin(request):
        return secure_response(JSONResponse({"detail":"Cross-origin mutation rejected"}, 403))
    if request.url.path == "/login":
        return secure_response(await call_next(request))
    # SQLite runs in a thread; avoid blocking the ASGI event loop.
    from starlette.concurrency import run_in_threadpool
    user = await run_in_threadpool(session_user, request)
    if not user:
        if request.url.path == "/" and request.method == "GET":
            return secure_response(RedirectResponse("/login", status_code=303))
        return secure_response(JSONResponse({"detail":"Authentication required"}, 401))
    tokens = set_identity(user, True)
    try:
        return secure_response(await call_next(request))
    finally:
        reset_identity(tokens)

class LoginPayload(BaseModel):
    username: str = Field(max_length=80)
    password: str = Field(max_length=1024)

@app.get("/login", response_class=HTMLResponse)
def login_page():
    return Path(__file__).with_name("login.html").read_text("utf-8")

@app.post("/login")
def login(payload: LoginPayload, request: Request):
    now = int(time.time())
    valid = (secrets.compare_digest(payload.username.encode(), os.environ["OMNI_WEB_USER"].encode())
             & secrets.compare_digest(payload.password.encode(), os.environ["OMNI_WEB_PASSWORD"].encode()))
    with vc.db() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT failures,window_start FROM omni_login_limit WHERE id=1").fetchone()
        failures, start = (row["failures"], row["window_start"]) if row and now-row["window_start"]<LOGIN_WINDOW else (0, now)
        if failures >= MAX_FAILURES:
            return JSONResponse({"detail":"Too many attempts. Try again in five minutes."}, 429)
        if not valid:
            con.execute("INSERT OR REPLACE INTO omni_login_limit VALUES(1,?,?)", (failures+1,start))
            return JSONResponse({"detail":"Invalid credentials"}, 401)
        con.execute("DELETE FROM omni_login_limit")
        con.execute("DELETE FROM omni_web_sessions WHERE expires_at<=?", (now,))
        old = request.cookies.get(COOKIE, "")
        if old:
            con.execute("DELETE FROM omni_web_sessions WHERE token_hash=?", (digest(old),))
        token = secrets.token_urlsafe(32)
        con.execute("INSERT INTO omni_web_sessions VALUES(?,?,?)", (digest(token),payload.username,now+SESSION_SECONDS))
    response = JSONResponse({"ok":True})
    response.set_cookie(COOKIE,token,max_age=SESSION_SECONDS,secure=True,httponly=True,samesite="strict",path="/")
    return response

@app.post("/logout")
def logout(request: Request):
    with vc.db() as con:
        con.execute("DELETE FROM omni_web_sessions WHERE token_hash=?", (digest(request.cookies.get(COOKIE,"")),))
    response=JSONResponse({"ok":True})
    response.delete_cookie(COOKIE,path="/",secure=True,httponly=True,samesite="strict")
    return response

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

@app.get("/tts/api/clone/drive-folders")
def drive_folders():
    import json
    from voice_tenant import owner
    from voice_clone_drive_spooler import rclone, REMOTE, DRIVE_ROOT
    prefix = "vs_" + owner() + "__"
    try:
        result = rclone(["lsjson", "--dirs-only", "--max-depth", "1", f"{REMOTE}:{DRIVE_ROOT}"], timeout=20)
        items = json.loads(result.stdout)
        if not isinstance(items, list):
            raise ValueError("Invalid listing")
        names = set()
        for item in items:
            name = item.get("Name", "") if isinstance(item, dict) else ""
            if isinstance(name, str) and name.startswith(prefix):
                short = name[len(prefix):]
                if short and len(name) <= 180 and "/" not in short and chr(92) not in short and not any(ord(c)<32 for c in short):
                    names.add(short)
        return {"ok":True, "folders":sorted(names, key=str.casefold)}
    except Exception:
        raise HTTPException(503, "Drive folders unavailable; use automatic destination or enter a new folder")
