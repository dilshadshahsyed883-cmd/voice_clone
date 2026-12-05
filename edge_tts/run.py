"""Direct-open single-process FastAPI service; no GPU or login."""
from __future__ import annotations
import asyncio, fcntl, hashlib, logging, os, re, secrets, shutil, tempfile, time, zipfile
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from pydantic import BaseModel, ConfigDict, Field, UUID4
from .catalog import VoiceCatalog
from .core import validate_script, split_script, MAX_CHUNK, PRODUCTION_CHUNK, PRODUCTION_STREAMS, MAX_SCRIPT
from .engine import render_job, generate_preview, verify_mp3, RenderStopped, work_signature
from .store import Store, Missing, Conflict, Capacity
from .sessions import Sessions, COOKIE_NAME, SESSION_AGE
from . import subscriptions as billing
from .groq_byok import Groq

LOG=logging.getLogger("edge_tts")
WEB=Path(__file__).parent/"web"
MAX_BODY=256*1024
MAX_JOB_BODY=1024*1024
MAX_BATCH_BODY=8*1024*1024
DATA_LIMIT=8*1024**3
JOB_RESERVE=128*1024**2
CHUNK_BYTES=4*1024**2
MIN_FREE=512*1024**2
ZIP_LIMIT=64*1024**2
ID_RE=re.compile(r"[a-f0-9]{32}")
VOICE_RE=re.compile(r"[A-Za-z0-9-]{1,100}")

class Strict(BaseModel):
    model_config=ConfigDict(extra="forbid")
class VoiceControls(Strict):
    rate:int=Field(default=0,ge=-50,le=50,strict=True)
    pitch:int=Field(default=0,ge=-100,le=100,strict=True)
    volume:int=Field(default=0,ge=-50,le=50,strict=True)
class GroqKey(Strict):
    key:str=Field(min_length=24,max_length=204)
class JobIn(VoiceControls):
    script:str=Field(min_length=1,max_length=MAX_SCRIPT)
    voice_id:str=Field(min_length=1,max_length=100)
    request_id:UUID4
class BatchIn(Strict):
    items:list[JobIn]=Field(min_length=1,max_length=10)
class Rename(Strict):
    title:str=Field(min_length=1,max_length=75)
class Filters(Strict):
    gender:str=Field(default="",max_length=100)
    language:str=Field(default="",max_length=100)
    country:str=Field(default="",max_length=100)
class Prefs(VoiceControls):
    voice_id:str=Field(default="",max_length=100)
    favorites:list[Annotated[str,Field(max_length=100)]]=Field(default_factory=list,max_length=1000)
    filters:Filters=Field(default_factory=Filters)
    only_favorites:bool=False
class Selection(Strict):
    ids:list[Annotated[str,Field(pattern=r"^[a-f0-9]{32}$")]]=Field(min_length=1,max_length=20)

def safe_id(id):
    if not ID_RE.fullmatch(id): raise Missing("Narration not found")
    return id

def name_for(title):
    base=re.sub(r'[^\w .-]+','_',title,flags=re.UNICODE).strip(" ._")[:75].rstrip(" .") or "Narration"
    if base.lower().endswith(".mp3"):
        base=base[:-4].rstrip(" .") or "Narration"
    if re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])",base.split(".")[0],re.IGNORECASE):
        base="_"+base
    return base+".mp3"

def unique_download_name(title, used):
    name=name_for(title)
    base=name[:-4]
    n=1
    while name.casefold() in used:
        name=f"{base} ({n}).mp3"
        n+=1
    used.add(name.casefold())
    return name

def voice_sample(v):
    samples={"en":"Hello, welcome to Voice Scene. This is a sample of my voice.",
       "ur":"السلام علیکم۔ یہ میری آواز کا ایک نمونہ ہے۔",
       "hi":"नमस्ते। यह मेरी आवाज़ का एक नमूना है।",
       "ar":"مرحباً، هذه عينة من صوتي.",
       "tr":"Merhaba, bu sesimin bir örneği.",
       "id":"Halo, ini contoh suara saya.",
       "es":"Hola, esta es una muestra de mi voz.",
       "fr":"Bonjour, voici un exemple de ma voix.",
       "de":"Hallo, dies ist eine Probe meiner Stimme.",
       "ja":"こんにちは。これは私の音声のサンプルです。",
       "zh":"你好，这是我的声音示例。",
       "ko":"안녕하세요. 제 목소리 샘플입니다.",
       "pt":"Olá, esta é uma amostra da minha voz.",
       "ru":"Здравствуйте, это образец моего голоса.",
       "bn":"নমস্কার। এটি আমার কণ্ঠের একটি নমুনা।"}
    return samples.get(v["locale"].split("-")[0],v["name"]+". 1, 2, 3, 4, 5.")

def render_profile(job, cache):
    # Preserve the original segmentation when retrying legacy cached jobs.
    signature=work_signature(job["script"].strip(),job["voice_id"],job.get("rate",0),job.get("pitch",0),job.get("volume",0),MAX_CHUNK)
    legacy=cache/(job["id"]+"-"+signature)
    return (MAX_CHUNK,10) if legacy.is_dir() and not legacy.is_symlink() else (PRODUCTION_CHUNK,PRODUCTION_STREAMS)

def job_reservation(script):
    # Account for all chunks plus a second full copy during FFmpeg merge.
    # The floor retains the existing budget for normal-length jobs.
    count=max(len(split_script(script,PRODUCTION_CHUNK)),len(split_script(script,MAX_CHUNK)))
    return max(JOB_RESERVE, 2*CHUNK_BYTES*count+8*1024**2)

def create_app(data_root=None, public_origin=None, catalog=None, renderer=render_job, previewer=generate_preview, start_worker=True, account_mode=None, account_mailer=None):
    if account_mode is None:
        mode=os.environ.get("EDGE_TTS_ACCOUNT_MODE","anonymous")
        if mode not in ("anonymous","registered"): raise RuntimeError("Invalid Edge account mode")
        account_mode=mode=="registered"
    if account_mode and account_mailer is None:
        from .account_mail import smtp_mailer
        account_mailer=smtp_mailer()
    root=Path(data_root or os.environ.get("EDGE_TTS_DATA_ROOT","/var/lib/edge-tts-web")).absolute()
    origin=public_origin or os.environ.get("EDGE_TTS_PUBLIC_ORIGIN","https://edge.scenebuilder.online")
    catalog=catalog or VoiceCatalog()
    out=root/"audio"; cache=root/"cache"; previews=root/"previews"
    wake=asyncio.Event(); stop=asyncio.Event(); upstream=asyncio.Lock(); admission=asyncio.Lock()
    write_events=deque(); preview_events=deque(); zip_busy=False
    store=None
    sessions=None
    accounts=None
    groq=None
    active_id=None; render_task=None; cancel_requested=False

    def safe_dirs():
        for p in (root,out,cache,previews):
            if p.is_symlink(): raise RuntimeError("Unsafe data directory")
            p.mkdir(parents=True,exist_ok=True,mode=0o700)
            if p.resolve()!=p or not p.is_dir(): raise RuntimeError("Unsafe data directory")

    def clean(id, audio=True):
        safe_id(id)
        if audio:
            for p in (out/(id+".mp3"),out/(id+".partial.mp3"),out/(id+".json"),out/(id+".partial.json")): p.unlink(missing_ok=True)
        for p in cache.glob(id+"-*"):
            if p.is_symlink(): p.unlink()
            elif p.is_dir(): shutil.rmtree(p)
            else: p.unlink()

    def expire_audio(retry_pending=False):
        expired=store.expire_completed()
        # Tombstones survive a crash or failed unlink; periodically retry.
        ids=store.tombstones() if retry_pending else expired
        for id in ids:
            try:
                clean(id)
                store.prune_tombstone(id)
            except (OSError,Missing): LOG.warning("Pending file cleanup for %s",id)

    async def retention_worker():
        while not stop.is_set():
            try: expire_audio(retry_pending=True)
            except Exception: LOG.exception("Audio retention sweep failed")
            try: await asyncio.wait_for(stop.wait(),timeout=30)
            except asyncio.TimeoutError: pass

    def storage_size():
        return sum(p.stat().st_size for p in root.rglob("*") if not p.is_symlink() and p.is_file())

    def capacity(extra_script=None, extra_bytes=0):
        reserve=sum(job_reservation(script) for script in store.active_scripts())+extra_bytes
        if extra_script is not None: reserve+=job_reservation(extra_script)
        if storage_size()+reserve>DATA_LIMIT or shutil.disk_usage(root).free<MIN_FREE+reserve:
            raise Capacity("Storage limit reached; delete old narrations")

    def rate_limit(events,max_events):
        t=time.monotonic()
        while events and events[0]<t-60: events.popleft()
        if len(events)>=max_events: raise HTTPException(429,"Too many requests; try again shortly")
        events.append(t)

    async def worker():
        nonlocal active_id,render_task,cancel_requested
        while not stop.is_set():
            job=store.claim()
            if job is None:
                wake.clear()
                try: await asyncio.wait_for(wake.wait(),timeout=1)
                except asyncio.TimeoutError: pass
                continue
            id=job["id"]
            active_id=id; cancel_requested=False; render_task=None
            try:
                async with upstream:
                    if cancel_requested: raise RenderStopped("Narration deleted")
                    chunk_size,streams=render_profile(job,cache)
                    render_task=asyncio.create_task(renderer(job_id=id,script=job["script"],voice=job["voice_id"],
                        chunk_size=chunk_size,parallel_chunks=streams,adaptive_throttle=True,
                        rate=job["rate"],pitch=job["pitch"],volume=job["volume"],
                        cache_dir=cache,output_dir=out,catalog=catalog,stopped=lambda:stop.is_set() or cancel_requested,
                        progress=lambda done,total:store.progress(id,done,total)))
                    # Shield the child so shutdown cannot deliver a second cancellation
                    # while the child is waiting for its blocking FFmpeg merge to finish.
                    path=await asyncio.shield(render_task)
                    if cancel_requested: raise RenderStopped("Narration deleted")
                    expected=out/(id+".mp3")
                    if Path(path)!=expected or expected.is_symlink(): raise RuntimeError("Unexpected audio path")
                    duration=verify_mp3(expected)/1000
                    store.finish(id,duration)
                    try: clean(id,audio=False)
                    except OSError: LOG.warning("Completed cache cleanup failed for %s",id)
            except (asyncio.CancelledError, RenderStopped):
                if render_task is not None and not render_task.done():
                    if not render_task.cancelling(): render_task.cancel()
                    await asyncio.gather(render_task,return_exceptions=True)
                if not stop.is_set() and not cancel_requested: store.fail(id,"Generation interrupted")
                if stop.is_set(): break
            except Exception as e:
                if not cancel_requested:
                    LOG.warning("Edge job %s failed: %s",id,type(e).__name__)
                    message=str(e) if isinstance(e,RuntimeError) and re.fullmatch(r"Chunk \d+/\d+ failed after 3 attempts: [A-Za-z0-9_]+",str(e)) else "Generation failed; retry the narration."
                    store.fail(id,message)
            finally:
                if cancel_requested:
                    # Child (including FFmpeg) has finished; no writer can race cleanup.
                    try: clean(id)
                    except OSError: LOG.warning("Pending file cleanup for %s",id)
                    store.finish_cancel(id)
                render_task=None; active_id=None; cancel_requested=False

    @asynccontextmanager
    async def lifespan(app):
        nonlocal store,sessions,accounts,groq
        safe_dirs(); lockpath=root/"service.lock"
        if lockpath.is_symlink(): raise RuntimeError("Unsafe service lock")
        fd=os.open(lockpath,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        task=None; retention_task=None; groq_task=None
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            basic_voices=os.environ.get("EDGE_TTS_BASIC_VOICES")
            allowed_voices=None if basic_voices is None else {v.strip() for v in basic_voices.split(",") if v.strip()}
            if allowed_voices is not None and (not allowed_voices or any(not VOICE_RE.fullmatch(v) for v in allowed_voices)):
                raise RuntimeError("Invalid basic voice allowlist")
            store=Store(root,account_mode=account_mode,basic_voices=allowed_voices); sessions=Sessions(store.session_key); store.recover()
            if account_mode:
                from .accounts import Accounts
                accounts=Accounts(store,account_mailer)
            groq=Groq(store,root,out)
            expire_audio(retry_pending=True)
            for partial in out.glob('*.partial.json'):
                if partial.is_file() and not partial.is_symlink(): partial.unlink()
            for orphan in out.glob('bulk-*.zip'):
                if orphan.is_file() and not orphan.is_symlink(): orphan.unlink()
            # Tombstones retained for duplicate protection and cleanup on restart.
            stop.clear()
            retention_task=asyncio.create_task(retention_worker())
            if start_worker:
                task=asyncio.create_task(worker())
                groq_task=asyncio.create_task(groq.worker(stop))
            app.state.store=store
            yield
        finally:
            stop.set(); wake.set()
            tasks=[t for t in (task,retention_task,groq_task) if t is not None]
            for t in tasks: t.cancel()
            if tasks: await asyncio.gather(*tasks,return_exceptions=True)
            os.close(fd)

    app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
    @app.exception_handler(RequestValidationError)
    async def invalid_request(request,error):
        # Pydantic error input and locations can echo credentials, tokens or private scripts.
        return JSONResponse({"detail":"Invalid request fields or format"},422,headers={"Cache-Control":"no-store"})
    @app.exception_handler(Missing)
    async def missing(request,e): return JSONResponse({"detail":str(e)},404)
    @app.exception_handler(Conflict)
    async def conflict(request,e): return JSONResponse({"detail":str(e)},409)
    @app.exception_handler(Capacity)
    async def full(request,e): return JSONResponse({"detail":str(e)},429)
    @app.exception_handler(billing.EntitlementError)
    async def entitlement(request,e): return JSONResponse({"detail":str(e)},403)
    @app.exception_handler(billing.QuotaExceeded)
    async def quota(request,e): return JSONResponse({"detail":str(e)},429)

    @app.middleware("http")
    async def guards(request:Request,call_next):
        method=request.method
        if method in ("POST","PUT","PATCH","DELETE"):
            incoming=request.headers.get("origin")
            host=request.headers.get("host","")
            local_hosts={"127.0.0.1:18875","localhost:18875","testserver"}
            local=host in local_hosts
            allowed={origin}
            if local: allowed.add("http://"+host)
            if (incoming and incoming not in allowed) or (not incoming and not local):
                return JSONResponse({"detail":"Same-origin request required"},403)
            if request.headers.get("sec-fetch-site")=="cross-site":
                return JSONResponse({"detail":"Cross-site mutation denied"},403)
            length=request.headers.get("content-length")
            body_limit=MAX_BODY
            if method=="POST" and request.url.path=="/api/jobs": body_limit=MAX_JOB_BODY
            elif method=="POST" and request.url.path=="/api/jobs/batch" and account_mode: body_limit=MAX_BATCH_BODY
            if request.headers.get("transfer-encoding") or (length is not None and (not length.isdecimal() or int(length)>body_limit)):
                return JSONResponse({"detail":"Request too large"},413)
            if length and int(length)>0 and request.headers.get("content-type","").split(";")[0].lower()!="application/json":
                return JSONResponse({"detail":"JSON required"},415)
            try: rate_limit(write_events,60)
            except HTTPException as e: return JSONResponse({"detail":e.detail},e.status_code)
        path=request.url.path
        if path=="/api/groq" or path=="/api/preferences" or path.startswith("/api/preferences/") or path=="/api/jobs" or path.startswith("/api/jobs/") or (account_mode and (path=="/api/voices" or path.startswith(("/api/voices/","/api/subscription/")) or path=="/api/subscription")):
            if account_mode:
                from .accounts import COOKIE
                account=accounts.session(request.cookies.get(COOKIE)) if accounts else None
                owner=account["id"] if account else None
            else:
                owner=sessions.owner(request.cookies.get(COOKIE_NAME)) if sessions else None
            if owner is None:
                return JSONResponse({"detail":"Workspace session required; reload the page"},401,headers={"Cache-Control":"no-store"})
            request.state.owner=owner
        # Enforce the expiry at access time as well as during periodic sweeps.
        if store is not None and (path=="/api/jobs" or path.startswith(("/api/jobs/","/s/"))):
            expire_audio()
        response=await call_next(request)
        response.headers["X-Content-Type-Options"]="nosniff"
        response.headers["X-Frame-Options"]="DENY"
        response.headers["Permissions-Policy"]="camera=(), microphone=(), geolocation=()"
        if origin.startswith("https://"): response.headers["Strict-Transport-Security"]="max-age=31536000"
        response.headers["Referrer-Policy"]="no-referrer"
        response.headers["Content-Security-Policy"]="default-src 'self'; script-src 'self' https://accounts.google.com/gsi/client; style-src 'self'; connect-src 'self' https://accounts.google.com/gsi/; frame-src https://accounts.google.com/gsi/; media-src 'self' blob:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        response.headers["Cross-Origin-Opener-Policy"]="same-origin-allow-popups"
        if request.url.path in ("/","/account","/generate") or request.url.path.startswith("/admin") or request.url.path.startswith(("/api/","/s/")): response.headers["Cache-Control"]="no-store"
        return response

    app.mount("/static",StaticFiles(directory=WEB),name="static")
    @app.get("/")
    async def index(request:Request):
        if account_mode:
            from .accounts import COOKIE
            account=accounts.session(request.cookies.get(COOKIE)) if accounts else None
            if not account:
                from . import marketing
                marketing.visit(store,request.query_params.get("utm_source"),request.query_params.get("utm_campaign"))
                return FileResponse(WEB/"landing.html",media_type="text/html")
        return FileResponse(WEB/"index.html",media_type="text/html")
    @app.get("/generate")
    async def generator(): return FileResponse(WEB/"index.html",media_type="text/html")
    @app.get("/healthz")
    async def health():
        if store is None: raise HTTPException(503,"Database not ready")
        return {"ok":True,"service":"edge-tts-web"}

    async def require_voice(id):
        if not VOICE_RE.fullmatch(id): raise HTTPException(422,"Invalid voice ID")
        try: return await catalog.require(id)
        except ValueError: raise HTTPException(422,"Choose an available Edge voice")
        except Exception: raise HTTPException(503,"Edge voice catalog unavailable")

    @app.get("/api/voices")
    async def voices(request:Request):
        try: voices=await catalog.list()
        except Exception: raise HTTPException(503,"Edge voice catalog unavailable")
        if account_mode and store.subscription(request.state.owner)["plan"]=="FREE":
            voices=[v for v in voices if v["id"] in store.basic_voices]
        return {"voices":voices}

    @app.get("/api/voices/{id}/preview")
    async def preview(id:str,request:Request,rate:int=Query(0,ge=-50,le=50),pitch:int=Query(0,ge=-100,le=100),volume:int=Query(0,ge=-50,le=50)):
        if account_mode: store.check_voice(request.state.owner,id)
        v=await require_voice(id)
        identity=id if (rate,pitch,volume)==(0,0,0) else f"{id}:{rate}:{pitch}:{volume}"
        key=hashlib.sha256(identity.encode()).hexdigest()
        target=previews/(key+".mp3")
        if target.is_symlink(): raise HTTPException(500,"Unsafe preview path")
        if target.is_file():
            try: verify_mp3(target); return FileResponse(target,media_type="audio/mpeg")
            except Exception: target.unlink(missing_ok=True)
        rate_limit(preview_events,12)
        if upstream.locked(): raise HTTPException(429,"Voice engine busy; try sample again shortly")
        async with upstream:
            async with admission: capacity(extra_bytes=CHUNK_BYTES)
            cached=[p for p in previews.glob("*.mp3") if p.is_file() and not p.is_symlink()]
            if len(cached)>=128:
                min(cached,key=lambda p:p.stat().st_mtime).unlink()
            try: await previewer(text=voice_sample(v),voice=id,target=target,catalog=catalog,rate=rate,pitch=pitch,volume=volume)
            except Exception: raise HTTPException(503,"Voice sample unavailable")
        return FileResponse(target,media_type="audio/mpeg")

    @app.get("/api/session")
    async def workspace_session(request:Request):
        if sessions is None: raise HTTPException(503,"Workspace not ready")
        if account_mode:
            from .accounts import COOKIE
            account=accounts.session(request.cookies.get(COOKIE))
            response=JSONResponse({"ok":account is not None,"mode":"registered","account":account})
            response.delete_cookie(COOKIE_NAME,path="/",secure=True,httponly=True,samesite="lax")
            return response
        response=JSONResponse({"ok":True})
        if sessions.owner(request.cookies.get(COOKIE_NAME)) is None:
            response.set_cookie(COOKIE_NAME,sessions.issue(),max_age=SESSION_AGE,httponly=True,secure=True,samesite="lax",path="/")
        return response

    @app.get("/api/preferences")
    async def prefs(request:Request): return store.preferences(owner=request.state.owner)
    @app.put("/api/preferences")
    async def put_prefs(body:Prefs,request:Request):
        if body.voice_id:
            if account_mode: store.check_voice(request.state.owner,body.voice_id)
            await require_voice(body.voice_id)
        if any(not VOICE_RE.fullmatch(x) for x in body.favorites): raise HTTPException(422,"Invalid favorite ID")
        data=body.model_dump();data["favorites"]=list(dict.fromkeys(data["favorites"]))
        store.save_preferences(data,owner=request.state.owner);return data

    @app.get("/api/groq")
    async def groq_status(request:Request): return groq.status(request.state.owner)
    @app.put("/api/groq")
    async def groq_save(body:GroqKey,request:Request): return await groq.save(request.state.owner,body.key.strip())
    @app.delete("/api/groq",status_code=204)
    async def groq_remove(request:Request):
        groq.remove(request.state.owner); return Response(status_code=204)

    @app.post("/api/jobs",status_code=202)
    async def submit(body:JobIn,request:Request):
        try: script=validate_script(body.script)
        except ValueError as e: raise HTTPException(422,str(e))
        request_id=str(body.request_id)
        old=store.existing(request_id,script,body.voice_id,body.rate,body.pitch,body.volume,owner=request.state.owner)
        if old: return {"id":old["id"],"status":old["status"]}
        voice=await require_voice(body.voice_id)
        async with admission:
            old=store.existing(request_id,script,body.voice_id,body.rate,body.pitch,body.volume,owner=request.state.owner)
            if old: return {"id":old["id"],"status":old["status"]}
            capacity(script);job=store.submit(request_id,script,voice,body.rate,body.pitch,body.volume,owner=request.state.owner)
        wake.set();return {"id":job["id"],"status":job["status"]}

    if account_mode:
        @app.get("/api/plans")
        async def plans():
            return {"plans":[{"id":name,**rules} for name,rules in billing.PLANS.items()]}

        @app.get("/api/subscription")
        async def subscription(request:Request):
            return store.subscription(request.state.owner)

        @app.get("/api/subscription/usage")
        async def usage_history(request:Request,page:int=Query(1,ge=1,le=100000),page_size:int=Query(20,ge=1,le=100)):
            return store.usage_history(request.state.owner,page,page_size)

        @app.get("/api/subscription/history")
        async def narration_history(request:Request,page:int=Query(1,ge=1,le=100000),page_size:int=Query(20,ge=1,le=100)):
            return store.narration_history(request.state.owner,page,page_size)

        @app.delete("/api/subscription/history/{id}",status_code=204)
        async def delete_archived_history(id:str,request:Request):
            store.delete_archived_history(safe_id(id),request.state.owner)
            return Response(status_code=204)

        @app.post("/api/jobs/batch",status_code=202)
        async def submit_batch(body:BatchIn,request:Request):
            owner=request.state.owner
            if store.subscription(owner)["plan"]!="PRO":
                raise billing.EntitlementError("Batch generation requires Pro")
            prepared=[]
            seen=set()
            for item in body.items:
                request_id=str(item.request_id)
                if request_id in seen: raise HTTPException(422,"Duplicate batch request IDs")
                seen.add(request_id)
                try: script=validate_script(item.script)
                except ValueError as e: raise HTTPException(422,str(e))
                voice=await require_voice(item.voice_id)
                prepared.append((request_id,script,voice,item.rate,item.pitch,item.volume))
            async with admission:
                additional=0
                for rid,script,voice,rate,pitch,volume in prepared:
                    if not store.existing(rid,script,voice["id"],rate,pitch,volume,owner=owner):
                        additional+=job_reservation(script)
                if additional: capacity(extra_bytes=additional)
                jobs=store.submit_batch(prepared,owner=owner)
            wake.set()
            return {"items":[{"id":job["id"],"status":job["status"]} for job in jobs]}

    @app.get("/api/jobs")
    async def jobs(request:Request,page:int=Query(1,ge=1),page_size:int=Query(20,ge=1,le=20)):
        result=store.list(page,page_size,owner=request.state.owner)
        for item in result['items']: item['transcription_status']=groq.job_state(item['id'])
        return result

    def chosen(body):
        if len(set(body.ids))!=len(body.ids): raise HTTPException(422,"Duplicate narration IDs")
        return body.ids

    def media(job):
        if job["status"]!="completed": raise Conflict("Audio not completed")
        path=out/(safe_id(job["id"])+".mp3")
        if path.is_symlink() or not path.is_file(): raise Missing("Audio file unavailable")
        return path

    def transcript(job):
        media(job)
        path=out/(safe_id(job["id"])+".json")
        if groq.job_state(job["id"])!="completed" or path.is_symlink() or not path.is_file():
            raise Missing("Transcription unavailable")
        return path

    def delete_ids(ids,owner):
        nonlocal cancel_requested
        processing=store.delete(ids,owner=owner)
        for id in ids:
            if id==active_id and id in processing:
                cancel_requested=True
                if render_task is not None and not render_task.done() and not render_task.cancelling():
                    render_task.cancel()
                continue
            try: clean(id)
            except OSError: LOG.warning("Pending file cleanup for %s",id)
            if id in processing: store.finish_cancel(id)
        wake.set()

    @app.post("/api/jobs/bulk-delete",status_code=204)
    async def bulk_delete(body:Selection,request:Request):
        delete_ids(chosen(body),request.state.owner);return Response(status_code=204)

    @app.post("/api/jobs/bulk-download")
    async def bulk_download(body:Selection,request:Request):
        nonlocal zip_busy
        if zip_busy: raise HTTPException(429,"Another ZIP download is active")
        entries=[(store.get(id,owner=request.state.owner),None) for id in chosen(body)]
        entries=[(j,media(j)) for j,_ in entries]
        transcripts={}
        for j,_ in entries:
            try: transcripts[j["id"]]=transcript(j)
            except Missing: pass
        size=sum(p.stat().st_size for _,p in entries)+sum(p.stat().st_size for p in transcripts.values())
        if size>ZIP_LIMIT: raise HTTPException(413,"ZIP limit is 64 MiB")
        async with admission: capacity(extra_bytes=size+1024**2)
        zip_busy=True
        path=None
        def cleanup_zip():
            nonlocal zip_busy
            try:
                if path: path.unlink(missing_ok=True)
            finally:
                zip_busy=False
        try:
            with tempfile.NamedTemporaryFile(prefix="bulk-",suffix=".zip",dir=out,delete=False) as tmp:
                path=Path(tmp.name)
            with zipfile.ZipFile(path,"w",compression=zipfile.ZIP_STORED) as z:
                used=set()
                for j,p in entries:
                    name=unique_download_name(j["title"],used)
                    z.write(p,name)
                    if j["id"] in transcripts: z.write(transcripts[j["id"]],name[:-4]+".json")
            return FileResponse(path,media_type="application/zip",filename="narrations.zip",background=BackgroundTask(cleanup_zip))
        except BaseException:
            cleanup_zip()
            raise

    @app.get("/api/jobs/{id}")
    async def get_job(id:str,request:Request): return store.public(store.get(safe_id(id),owner=request.state.owner),detail=True)
    @app.patch("/api/jobs/{id}",status_code=204)
    async def rename(id:str,body:Rename,request:Request):
        title=body.title.strip()
        if not title: raise HTTPException(422,"Enter a name")
        store.rename(safe_id(id),title,owner=request.state.owner);return Response(status_code=204)
    @app.delete("/api/jobs/{id}",status_code=204)
    async def delete(id:str,request:Request):
        delete_ids([safe_id(id)],request.state.owner);return Response(status_code=204)
    @app.post("/api/jobs/{id}/retry",status_code=202)
    async def retry(id:str,request:Request):
        safe_id(id)
        async with admission:
            job=store.get(id,owner=request.state.owner)
            capacity(job["script"]);store.retry(id,owner=request.state.owner)
        wake.set();return {"id":id,"status":"queued"}
    @app.get("/api/jobs/{id}/audio")
    async def audio(id:str,request:Request):
        j=store.get(safe_id(id),owner=request.state.owner);return FileResponse(media(j),media_type="audio/mpeg")
    @app.get("/api/jobs/{id}/download")
    async def download(id:str,request:Request):
        j=store.get(safe_id(id),owner=request.state.owner);return FileResponse(media(j),media_type="audio/mpeg",filename=name_for(j["title"]))
    @app.get("/api/jobs/{id}/transcript")
    async def download_transcript(id:str,request:Request):
        j=store.get(safe_id(id),owner=request.state.owner)
        return FileResponse(transcript(j),media_type="application/json",filename=name_for(j["title"])[:-4]+".json")
    @app.post("/api/jobs/{id}/share")
    async def share(id:str,request:Request):
        token=store.share(safe_id(id),secrets.token_urlsafe(32),owner=request.state.owner);return {"url":origin.rstrip("/")+"/s/"+token}
    @app.delete("/api/jobs/{id}/share",status_code=204)
    async def unshare(id:str,request:Request):
        store.share(safe_id(id),owner=request.state.owner);return Response(status_code=204)
    @app.get("/s/{token}")
    async def shared(token:str):
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}",token): raise Missing("Share link not found")
        return FileResponse(media(store.shared(token)),media_type="audio/mpeg")
    if account_mode:
        from .account_routes import install
        install(app,lambda:accounts,WEB)
    return app

if __name__=="__main__":
    import uvicorn
    host=os.environ.get("EDGE_TTS_HOST","127.0.0.1")
    port=int(os.environ.get("EDGE_TTS_PORT","18875"))
    if host!="127.0.0.1" or port in (18873,18874): raise SystemExit("Unsafe Edge listen address")
    uvicorn.run(create_app(),host=host,port=port,workers=1,limit_concurrency=32,access_log=False,proxy_headers=False,timeout_graceful_shutdown=30)
