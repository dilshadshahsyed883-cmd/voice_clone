"""Standalone private OmniVoice control plane; no other TTS engines exposed."""
import os
from typing import Literal
import re
import hashlib
import time
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, FileResponse, StreamingResponse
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
import groq_local as groq
import worker_registry
from voice_tenant import set_identity, reset_identity

@asynccontextmanager
async def lifespan(app):
    username = os.environ.get("OMNI_WEB_USER", "")
    password = os.environ.get("OMNI_WEB_PASSWORD", "")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,40}", username) or len(password) < 20:
        raise RuntimeError("Set independent OmniVoice credentials (password >=20 characters)")
    vc.init_storage()
    groq.migrate()
    with vc.db() as con:
        worker_registry.migrate(con)
        con.execute('CREATE TABLE IF NOT EXISTS omni_web_sessions (token_hash TEXT PRIMARY KEY, username TEXT NOT NULL, expires_at INTEGER NOT NULL)')
        con.execute('CREATE TABLE IF NOT EXISTS omni_login_limit (id INTEGER PRIMARY KEY CHECK(id=1), failures INTEGER NOT NULL, window_start INTEGER NOT NULL)')
        con.execute('DELETE FROM omni_web_sessions WHERE expires_at<=?', (int(time.time()),))
    yield

app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(worker_registry.router)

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
allowed = {"/tts/api/clone/profiles",
           
           "/tts/clone/audio/{filename}",
           "/tts/api/clone/batches/{batch_id}/pause", "/tts/api/clone/batches/{batch_id}/resume",
           "/tts/api/clone/batches/{batch_id}/skip"}
for route in vc.router.routes:
    if isinstance(route, APIRoute) and ((route.path.startswith("/tts/api/clone/omnivoice/") and not route.path.startswith("/tts/api/clone/omnivoice/design/") and not route.path.endswith("/test-generation")) or route.path in allowed):
        if route.path == "/tts/api/clone/profiles" and "POST" in route.methods:
            continue
        app.router.routes.append(route)

@app.post("/tts/api/clone/profiles")
def profile(payload: vc.CloneProfileCreate):
    engine = worker_registry.active_engine()
    lang = "en" if payload.reference_language=="auto" else payload.reference_language
    if engine=="chatterbox" and vc._language_base(lang)!="en":
        raise HTTPException(400,"Chatterbox Turbo supports English only")
    return vc.create_profile(payload.model_copy(update={"engine_pref":("auto" if payload.reference_text.strip() else engine), "reference_language":lang}))

def omni_payload(payload):
    language="en" if vc._language_base(payload.language)=="auto" else vc._language_base(payload.language)
    engine = worker_registry.active_engine()
    if engine=="chatterbox" and language!="en":
        raise HTTPException(400,"Chatterbox Turbo supports English only")
    if language not in vc.OMNIVOICE_LANGUAGES:
        raise HTTPException(400, "Select a supported OmniVoice language")
    settings=payload.settings
    if engine=="chatterbox":
        with vc.db() as con:
            settings={"flash_"+k:v for k,v in worker_registry.inference_settings(con).items()}
    return payload.model_copy(update={"engine":engine, "preset":"narration", "drive_folder":"", "language":language, "settings":settings})

@app.post("/tts/api/clone/generate")
def generate(payload: vc.CloneGenerateRequest):
    return vc.queue_clone(omni_payload(payload))

@app.post("/tts/api/clone/batch")
def batch(payload: vc.CloneBatchRequest):
    return vc.queue_clone_batch(omni_payload(payload))

class FlashBenchmark(BaseModel):
    profile_id: str = Field(min_length=8,max_length=64)
    text: str = Field(min_length=1,max_length=4000)
    speed: float = Field(default=1.0,ge=0.7,le=1.3)
    backend: Literal["torch","flashinfer"] = "torch"

@app.post("/tts/api/clone/workers/chatterbox/benchmark")
def flash_benchmark(payload: FlashBenchmark):
    if worker_registry.active_engine()!="chatterbox":
        raise HTTPException(409,"Select Chatterbox first")
    import uuid
    # Explicit benchmark jobs go through the same authenticated, owner-scoped
    # production queue, rather than bypassing lifecycle or GPU exclusivity.
    ids=[]
    tag=uuid.uuid4().hex[:8]
    for size in (1,2,4):
        try:
            item=vc.queue_clone(vc.CloneGenerateRequest(profile_id=payload.profile_id,text=payload.text,language="en",engine="chatterbox",speed=payload.speed,title=f"Flash benchmark {tag} {payload.backend} B{size}",settings={"flash_backend":payload.backend,"flash_batch_size":size,"flash_benchmark":True}))
            ids.append(item["job"]["job_id"])
        except HTTPException as exc:
            if not ids: raise
            return {"ok":True,"job_ids":ids,"warning":"Partial benchmark queued: "+str(exc.detail)}
    return {"ok":True,"job_ids":ids}

@app.post("/tts/api/clone/jobs/{job_id}/{action}")
def queue_action(job_id: str, action: str):
    """Serialize queue mutations against dispatcher claims."""
    if action not in {"pause", "resume", "cancel", "retry"}:
        raise HTTPException(404, "Unknown queue action")
    from voice_tenant import owner
    with vc.db() as con:
        con.execute("BEGIN IMMEDIATE")
        job = con.execute("SELECT * FROM jobs WHERE job_id=? AND owner_username=? AND engine IN ('omnivoice','chatterbox')", (job_id, owner())).fetchone()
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

    return {"ok": True, "job_id": job_id, "action": action}


class GroqKey(BaseModel):
    key: str = Field(max_length=220)

@app.get("/tts/api/clone/groq")
def groq_status():
    from voice_tenant import owner
    return {"ok":True,"configured":groq.configured(owner())}

@app.post("/tts/api/clone/groq")
def groq_save(payload: GroqKey):
    from voice_tenant import owner
    return groq.save(owner(),payload.key)

@app.delete("/tts/api/clone/groq")
def groq_remove():
    from voice_tenant import owner
    return groq.remove(owner())

@app.get("/tts/api/clone/jobs")
def local_jobs(limit: int=100):
    from voice_tenant import owner
    with vc.db() as db:
        rows=db.execute("""SELECT j.*,p.name profile_name,COALESCE(g.state,'disabled') transcription_status
            FROM jobs j JOIN profiles p ON p.profile_id=j.profile_id
            LEFT JOIN omni_groq_jobs g ON g.job_id=j.job_id WHERE j.owner_username=? AND p.owner_username=?
            ORDER BY j.created_at DESC LIMIT ?""",(owner(),owner(),max(1,min(limit,100)))).fetchall()
    items=[]
    for r in rows:
        v=vc._job_payload(r,r["profile_name"])
        v.update(queue_paused=bool(r["queue_paused"]),transcription_status=r["transcription_status"],script=r["text"])
        items.append(v)
    return {"ok":True,"jobs":items}

def owned_job(job_id):
    from voice_tenant import owner
    with vc.db() as db:
        row=db.execute("SELECT j.*,COALESCE(g.state,'disabled') transcription_status FROM jobs j LEFT JOIN omni_groq_jobs g ON g.job_id=j.job_id WHERE j.job_id=? AND j.owner_username=?",(job_id,owner())).fetchone()
    if not row:
        raise HTTPException(404,"Narration not found")
    return row

@app.get("/tts/api/clone/jobs/{job_id}/download")
def download(job_id: str):
    r=owned_job(job_id)
    path=vc.AUDIO_DIR/str(r["audio_file"] or "")
    if r["status"]!="completed" or path.parent!=vc.AUDIO_DIR or not path.is_file():
        raise HTTPException(404,"Audio unavailable")
    return FileResponse(path,media_type="audio/wav",filename=(r["output_basename"] or job_id)+".wav")

@app.get("/tts/api/clone/jobs/{job_id}/transcript")
def transcript(job_id: str):
    r=owned_job(job_id)
    path=groq.transcript_path(job_id)
    if r["transcription_status"]!="completed" or not path.is_file():
        raise HTTPException(404,"Transcript unavailable")
    return FileResponse(path,media_type="application/json",filename=(r["output_basename"] or job_id)+".json")

def delete_local(job_id: str):
    from voice_tenant import owner
    with vc.db() as db:
        db.execute("BEGIN IMMEDIATE")
        r=db.execute("SELECT * FROM jobs WHERE job_id=? AND owner_username=?",(job_id,owner())).fetchone()
        if not r:
            raise HTTPException(404,"Narration not found")
        if r["status"]=="processing":
            raise HTTPException(409,"Active remote generation cannot yet be cancelled; wait for completion")
        db.execute("DELETE FROM jobs WHERE job_id=?",(job_id,))
    if r["audio_file"]:
        (vc.AUDIO_DIR/r["audio_file"]).unlink(missing_ok=True)
    vc._cleanup_text_rel(str(r["text_file"] or ""))
    groq.transcript_path(job_id).unlink(missing_ok=True)
    return {"ok":True}

@app.delete("/tts/api/clone/jobs/{job_id}")
def delete_job(job_id: str):
    return delete_local(job_id)

class JobIds(BaseModel):
    ids: list[str] = Field(min_length=1,max_length=100)

class RenamePayload(BaseModel):
    title: str = Field(min_length=1,max_length=180)

@app.patch("/tts/api/clone/jobs/{job_id}")
def rename_job(job_id: str,payload: RenamePayload):
    from voice_tenant import owner
    title=payload.title.strip()
    if not title or "/" in title or chr(92) in title or any(ord(c)<32 for c in title):
        raise HTTPException(422,"Enter a valid narration name")
    with vc.db() as db:
        result=db.execute("UPDATE jobs SET title=?,output_basename=? WHERE job_id=? AND owner_username=?",(title,title,job_id,owner()))
        if not result.rowcount:
            raise HTTPException(404,"Narration not found")
    return {"ok":True}

@app.post("/tts/api/clone/jobs/bulk-delete")
def bulk_delete(payload: JobIds):
    from voice_tenant import owner
    ids=list(dict.fromkeys(payload.ids))
    with vc.db() as db:
        db.execute("BEGIN IMMEDIATE")
        rows=[db.execute("SELECT * FROM jobs WHERE job_id=? AND owner_username=?",(id,owner())).fetchone() for id in ids]
        if any(r is None for r in rows):
            raise HTTPException(404,"Narration not found")
        if any(r["status"]=="processing" for r in rows):
            raise HTTPException(409,"Active remote generation cannot be cancelled; wait for completion")
        db.executemany("DELETE FROM jobs WHERE job_id=?",[(id,) for id in ids])
    for r in rows:
        if r["audio_file"]:
            (vc.AUDIO_DIR/r["audio_file"]).unlink(missing_ok=True)
        vc._cleanup_text_rel(str(r["text_file"] or ""))
        groq.transcript_path(r["job_id"]).unlink(missing_ok=True)
    return {"ok":True}

@app.post("/tts/api/clone/jobs/bulk-download")
def bulk_download(payload: JobIds):
    import tempfile
    import zipfile
    ids=list(dict.fromkeys(payload.ids))
    archive=tempfile.TemporaryFile(dir=vc.TMP_DIR)
    names=set()
    try:
        with zipfile.ZipFile(archive,"w",compression=zipfile.ZIP_STORED) as z:
            for id in ids:
                r=owned_job(id)
                if r["status"]!="completed" or r["transcription_status"] in {"pending","running"}:
                    raise HTTPException(409,"Select completed narrations with finished transcription")
                audio=vc.AUDIO_DIR/str(r["audio_file"] or "")
                if audio.parent!=vc.AUDIO_DIR or not audio.is_file():
                    raise HTTPException(404,"Audio unavailable")
                stem=r["output_basename"] or id
                if stem in names:
                    stem += "-"+id
                names.add(stem)
                z.write(audio,stem+".wav")
                if r["transcription_status"]=="completed":
                    path=groq.transcript_path(id)
                    if not path.is_file():
                        raise HTTPException(404,"Transcript unavailable")
                    z.write(path,stem+".json")
        archive.seek(0)
    except Exception:
        archive.close()
        raise
    def stream():
        try:
            while chunk:=archive.read(1024*1024):
                yield chunk
        finally:
            archive.close()
    return StreamingResponse(stream(),media_type="application/zip",headers={"Content-Disposition":'attachment; filename="narrations.zip"'})

@app.delete("/tts/api/clone/profiles/{profile_id}")
def delete_profile_local(profile_id: str):
    from voice_tenant import owner
    with vc.db() as db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT * FROM profiles WHERE profile_id=? AND owner_username=?",(profile_id,owner())).fetchone()
        if not row:
            raise HTTPException(404,"Profile not found")
        if db.execute("SELECT 1 FROM jobs WHERE profile_id=? LIMIT 1",(profile_id,)).fetchone():
            raise HTTPException(409,"Delete associated narrations first")
        db.execute("DELETE FROM profiles WHERE profile_id=?",(profile_id,))
    (vc.SAMPLES_DIR/row["sample_file"]).unlink(missing_ok=True)
    return {"ok":True}

class ReferenceTranscription(BaseModel):
    audio_base64: str = Field(min_length=1,max_length=16777216)
    source_filename: str = Field(min_length=1,max_length=180)
    language: str = Field(max_length=16)
    consent: bool = False

@app.post("/tts/api/clone/profiles/transcribe")
def transcribe_reference(payload: ReferenceTranscription):
    import base64
    from voice_tenant import owner
    if not payload.consent:
        raise HTTPException(400,"Permission confirmation required")
    language=vc._language_base(payload.language)
    if language not in vc.OMNIVOICE_LANGUAGES:
        raise HTTPException(400,"Unsupported reference language")
    try:
        raw=base64.b64decode(payload.audio_base64,validate=True)
    except Exception:
        raise HTTPException(400,"Invalid reference audio") from None
    return {"ok":True,"text":groq.reference_text(owner(),raw,payload.source_filename,language)}

@app.get("/tts/api/clone/profiles/{profile_id}/audio")
def profile_audio(profile_id: str):
    from voice_tenant import owner
    with vc.db() as db:
        row=db.execute("SELECT sample_file FROM profiles WHERE profile_id=? AND owner_username=?",(profile_id,owner())).fetchone()
    if not row:
        raise HTTPException(404,"Profile not found")
    path=vc.SAMPLES_DIR/row["sample_file"]
    if path.parent!=vc.SAMPLES_DIR or path.is_symlink() or not path.is_file():
        raise HTTPException(404,"Reference audio unavailable")
    return FileResponse(path,media_type="audio/wav")

class ProfileRename(BaseModel):
    name: str = Field(min_length=1,max_length=80)

@app.patch("/tts/api/clone/profiles/{profile_id}")
def rename_profile(profile_id: str,payload: ProfileRename):
    from voice_tenant import owner
    name=payload.name.strip()
    if not name or any(ord(c)<32 for c in name):
        raise HTTPException(422,"Enter a valid profile name")
    with vc.db() as db:
        changed=db.execute("UPDATE profiles SET name=? WHERE profile_id=? AND owner_username=?",(name,profile_id,owner())).rowcount
        if not changed:
            raise HTTPException(404,"Profile not found")
    return {"ok":True}

@app.get("/tts/api/clone/gpu-lifecycle")
def gpu_lifecycle_status(cached: bool = False):
    from salad_lifecycle import status
    from status_view import read_status
    return read_status("omnivoice-lifecycle", status, cached)

@app.post("/tts/api/clone/gpu-lifecycle/start")
def gpu_lifecycle_start():
    import requests
    from salad_lifecycle import manual_start
    try:
        return manual_start()
    except (ValueError,requests.RequestException):
        raise HTTPException(409,"Start not confirmed. Check dedicated group configuration and Salad state; do not repeat an uncertain start.") from None

class LifecycleSettings(BaseModel):
    organization: str = Field(min_length=2,max_length=63)
    project: str = Field(min_length=2,max_length=63)
    group: str = Field(min_length=2,max_length=63)
    exclusive: bool
    threshold: int = Field(ge=1,le=100)
    timer: int = Field(ge=5,le=600)
    idle_timeout: int | None = Field(default=None,ge=30,le=3600)

@app.post("/tts/api/clone/gpu-lifecycle/config")
def save_lifecycle_config(payload: LifecycleSettings):
    import requests
    from salad_lifecycle import configure
    try:
        return configure(payload.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from None
    except requests.RequestException:
        raise HTTPException(503,"Salad management API unavailable") from None
