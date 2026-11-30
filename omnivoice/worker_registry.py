"""Persistent configuration and guarded dual-worker lifecycle."""
import json
import re
import time
from datetime import datetime
from uuid import UUID
import requests
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import voice_clone_api as vc

router = APIRouter(prefix="/tts/api/clone")
Engine = Literal["omnivoice", "chatterbox"]

DEFAULT = {"endpoint_url": "", "organization": "", "project": "", "group": "",
           "threshold": 8, "timer": 20, "idle_timeout": 60, "exclusive": True}


INFERENCE_DEFAULT = {"backend":"torch","batch_size":2}

class InferenceSettings(BaseModel):
    backend: Literal["torch","flashinfer"] = "torch"
    batch_size: Literal[1,2,4,8] = 2

class WorkerSelection(BaseModel):
    worker: Engine


class ChatterboxPatch(BaseModel):
    endpoint_url: str | None = Field(default=None, min_length=8, max_length=500)
    organization: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    project: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    group: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    threshold: int | None = Field(default=None, ge=1, le=100)
    timer: int | None = Field(default=None, ge=5, le=600)
    idle_timeout: int | None = Field(default=None, ge=30, le=3600)
    exclusive: bool | None = None
    salad_api_key: str = Field(default="", max_length=4096)
    api_token: str = Field(default="", max_length=4096)


class ChatterboxConfig(BaseModel):
    endpoint_url: str = Field(min_length=8, max_length=500)
    organization: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    project: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    group: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    threshold: int = Field(default=8, ge=1, le=100)
    timer: int = Field(default=20, ge=5, le=600)
    idle_timeout: int | None = Field(default=None, ge=30, le=3600)
    exclusive: bool = True
    salad_api_key: str = Field(default="", max_length=4096)
    api_token: str = Field(default="", max_length=4096)


def migrate(con):
    con.execute("""CREATE TABLE IF NOT EXISTS voice_worker_view (
        id INTEGER PRIMARY KEY CHECK(id=1),
        worker TEXT NOT NULL CHECK(worker IN ('omnivoice','chatterbox')))""")
    con.execute("INSERT OR IGNORE INTO voice_worker_view VALUES(1,'omnivoice')")
    con.execute("CREATE TABLE IF NOT EXISTS chatterbox_inference (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)")
    con.execute("""CREATE TABLE IF NOT EXISTS voice_worker_staged (
        worker TEXT PRIMARY KEY CHECK(worker='chatterbox'), value TEXT NOT NULL)""")


def inference_settings(con):
    migrate(con)
    row=con.execute("SELECT value FROM chatterbox_inference WHERE id=1").fetchone()
    return InferenceSettings.model_validate(json.loads(row[0]) if row else INFERENCE_DEFAULT).model_dump()

@router.get("/workers/chatterbox/inference")
def get_inference():
    with vc.db() as con:
        return {"ok":True,**inference_settings(con)}

@router.put("/workers/chatterbox/inference")
def save_inference(payload: InferenceSettings):
    with vc.db() as con:
        con.execute("BEGIN IMMEDIATE")
        migrate(con)
        con.execute("INSERT OR REPLACE INTO chatterbox_inference VALUES(1,?)",(json.dumps(payload.model_dump()),))
        return {"ok":True,**payload.model_dump()}


def cb_journal(con):
    con.execute("CREATE TABLE IF NOT EXISTS chatterbox_qualification (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)")
    row = con.execute("SELECT value FROM chatterbox_qualification WHERE id=1").fetchone()
    return json.loads(row[0]) if row else {}


def cb_save_journal(con, value):
    con.execute("CREATE TABLE IF NOT EXISTS chatterbox_qualification (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)")
    con.execute("INSERT OR REPLACE INTO chatterbox_qualification VALUES(1,?)", (json.dumps(value),))


def secret_path():
    # Do not share or overwrite the existing OmniVoice credentials.
    return vc.ROOT / "worker-secrets" / "chatterbox.json"


def secrets():
    path = secret_path()
    if not path.exists():
        return {}
    return json.loads(path.read_text("utf-8"))


def public(con):
    migrate(con)
    worker = con.execute("SELECT worker FROM voice_worker_view WHERE id=1").fetchone()[0]
    row = con.execute("SELECT value FROM voice_worker_staged WHERE worker='chatterbox'").fetchone()
    config = {**DEFAULT, **(json.loads(row[0]) if row else {})}
    keys = secrets()
    return {"ok": True, "selected_config": worker, "active_engine": worker,
            "workers": ["omnivoice", "chatterbox"],
            "chatterbox": {**config, "inference":inference_settings(con), "saved": bool(row),
                           "salad_api_key_configured": bool(keys.get("salad_api_key")),
                           "api_token_configured": bool(keys.get("api_token")),
                           "production_ready": bool(config["endpoint_url"] and config["organization"] and config["project"] and config["group"] and keys.get("salad_api_key") and keys.get("api_token"))}}


def active_engine():
    with vc.db() as con:
        return public(con)["selected_config"]


def cb_ready(cb, keys):
    try:
        response = requests.get(cb["endpoint_url"] + "/readyz", headers={"Salad-Api-Key":keys["salad_api_key"],"Authorization":"Bearer "+keys["api_token"]}, timeout=(3,5), allow_redirects=False)
        payload = response.json()
        return response.status_code == 200 and payload.get("ready") is True and payload.get("engine") == "chatterbox" and payload.get("variant") in {"turbo", "flash"}
    except (requests.RequestException, ValueError, KeyError, AttributeError):
        return False


def cb_token_verified(cb, keys):
    """Probe a non-existent job through the protected generation API without submitting work."""
    try:
        response = requests.get(cb["endpoint_url"] + "/v1/jobs/" + "0"*32, headers={"Salad-Api-Key":keys["salad_api_key"],"Authorization":"Bearer "+keys["api_token"]}, timeout=(3,5), allow_redirects=False)
        return response.status_code == 404 and response.json().get("detail") == "Unknown job"
    except (requests.RequestException, ValueError, KeyError, AttributeError):
        return False


def cb_dispatch_binding():
    with vc.db() as con:
        con.execute("BEGIN IMMEDIATE")
        try:
            path, headers, state, cb, keys = cb_binding(con)
            journal=cb_journal(con)
            if not journal or journal.get("path")!=path or journal.get("stop_intent") or state!="running":
                return None
            require_peer_stopped(con, "chatterbox")
            if not cb_ready(cb,keys):
                return None
            return cb["endpoint_url"], {"Salad-Api-Key":keys["salad_api_key"],"Authorization":"Bearer "+keys["api_token"]}
        except (ValueError, requests.RequestException):
            return None


def cb_before_claim(con):
    journal=cb_journal(con)
    if not journal or journal.get("stop_intent"):
        return False
    journal.pop("idle_since",None)
    cb_save_journal(con,journal)
    return True


def require_peer_stopped(con, engine):
    """Check under BEGIN IMMEDIATE before journaling any managed start."""
    from salad_lifecycle import settings, group_path, record, binding, verified_group, get
    view = public(con)
    if view["selected_config"] != engine:
        raise ValueError("Select this worker in GPU Config before starting")
    if engine == "chatterbox":
        omni = settings(con)
        if not group_path(omni):
            raise ValueError("Verify the OmniVoice group first")
        pending = record(con)
        if pending.get("intent") or pending.get("uncertain"):
            raise ValueError("OmniVoice operation has not been reconciled")
        if con.execute("SELECT 1 FROM jobs WHERE engine='omnivoice' AND status IN ('waiting_worker','processing') LIMIT 1").fetchone():
            raise ValueError("Finish OmniVoice jobs before starting Chatterbox")
        path, image, headers = binding(omni)
        if verified_group(path, image, headers) != "stopped":
            raise ValueError("OmniVoice must be confirmed stopped first")
        return
    if engine != "omnivoice":
        raise ValueError("Unknown worker")
    if cb_journal(con):
        raise ValueError("Chatterbox qualification session must be stopped and reconciled first")
    cb = view["chatterbox"]
    if not cb["saved"] or not any(cb.get(k) for k in ("endpoint_url", "organization", "project", "group")):
        return
    require_chatterbox_stopped(cb, secrets())


def require_chatterbox_stopped(cb, keys):
    from salad_lifecycle import get
    names = [cb.get(k, "") for k in ("organization", "project", "group")]
    if not all(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", n) for n in names) or not keys.get("salad_api_key") or not cb.get("endpoint_url"):
        raise ValueError("Complete Chatterbox configuration before starting another worker")
    path = "/organizations/{}/projects/{}/containers/{}".format(*names)
    group = get(path, {"Salad-Api-Key": keys["salad_api_key"], "Accept": "application/json", "Cache-Control": "no-cache"})
    network = group.get("networking") or {}
    dns = str(network.get("dns") or "").rstrip("/")
    if dns and not dns.startswith("https://"):
        dns = "https://" + dns
    if (type(group.get("replicas")) is not int or group["replicas"] != 1
            or group.get("autostart_policy") is not False or group.get("scheduled_scaling_enabled") is True or group.get("pending_change")
            or network.get("auth") is not True or dns != cb["endpoint_url"]
            or (group.get("current_state") or {}).get("status") != "stopped"):
        raise ValueError("Chatterbox must be a verified, authenticated, stopped group with autostart disabled")


@router.get("/workers")
def get_workers():
    with vc.db() as con:
        return public(con)


@router.post("/workers/selection")
def select_worker(payload: WorkerSelection):
    with vc.db() as con:
        con.execute("BEGIN IMMEDIATE")
        migrate(con)
        if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone() and con.execute("SELECT 1 FROM jobs WHERE engine<>? AND status IN ('waiting_worker','processing') LIMIT 1",(payload.worker,)).fetchone():
            raise HTTPException(409,"Finish or cancel current worker jobs before switching")
        con.execute("UPDATE voice_worker_view SET worker=? WHERE id=1", (payload.worker,))
        return public(con)


@router.post("/workers/chatterbox/config")
def save_chatterbox(payload: ChatterboxConfig):
    return patch_chatterbox(ChatterboxPatch(**payload.model_dump()))


@router.patch("/workers/chatterbox/config")
def patch_chatterbox(payload: ChatterboxPatch):
    from salad_lifecycle import settings as omni_lifecycle_settings
    changes = payload.model_dump(exclude_none=True, exclude={"salad_api_key", "api_token"})
    if "endpoint_url" in changes:
        try:
            endpoint = vc._validate_salad_endpoint(changes["endpoint_url"])
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        if endpoint != "https://" + endpoint.split("://", 1)[1].split("/", 1)[0]:
            raise HTTPException(400, "Use the dedicated Salad gateway root URL")
        changes["endpoint_url"] = endpoint
    with vc.db() as con:
        con.execute("BEGIN IMMEDIATE")
        migrate(con)
        if cb_journal(con):
            raise HTTPException(409, "Stop Chatterbox qualification before changing settings")
        row = con.execute("SELECT value FROM voice_worker_staged WHERE worker='chatterbox'").fetchone()
        config = {**DEFAULT, **(json.loads(row[0]) if row else {}), **changes}
        endpoint = config["endpoint_url"]
        omni = vc.effective_omnivoice_config()
        omni_endpoint = str(omni.get("saved_endpoint_url") or omni.get("endpoint_url") or "").rstrip("/")
        if omni_endpoint and endpoint == omni_endpoint:
            raise HTTPException(409, "Chatterbox must use a separate Salad endpoint")
        old = omni_lifecycle_settings(con)
        if all(config[k] and config[k] == old.get(k) for k in ("organization", "project", "group")):
            raise HTTPException(409, "Chatterbox must use a separate Salad container group")
        keys = secrets()
        for field in ("salad_api_key", "api_token"):
            value = getattr(payload, field).strip()
            if value:
                if re.search(r"[\x00-\x1f\x7f]", value):
                    raise HTTPException(400, "Invalid credential characters")
                keys[field] = value
        if keys:
            vc._atomic_write(secret_path(), json.dumps(keys) + "\n", mode=0o600)
        con.execute("INSERT OR REPLACE INTO voice_worker_staged VALUES('chatterbox',?)",
                    (json.dumps(config),))
        return public(con)


def cb_binding(con):
    from salad_lifecycle import get
    cb = public(con)["chatterbox"]
    keys = secrets()
    names = [cb.get(k, "") for k in ("organization", "project", "group")]
    if not all(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", n) for n in names) or not cb["endpoint_url"] or not keys.get("salad_api_key") or not keys.get("api_token") or not cb["exclusive"]:
        raise ValueError("Complete exclusive Chatterbox connection and lifecycle settings")
    path = "/organizations/{}/projects/{}/containers/{}".format(*names)
    headers = {"Salad-Api-Key": keys["salad_api_key"], "Accept": "application/json", "Cache-Control": "no-cache"}
    group = get(path, headers)
    network = group.get("networking") or {}
    dns = str(network.get("dns") or "").rstrip("/")
    if dns and not dns.startswith("https://"):
        dns = "https://" + dns
    image = str((group.get("container") or {}).get("image") or "")
    if not image.strip():
        raise ValueError("Container image missing in Salad")
    if type(group.get("replicas")) is not int or group["replicas"] != 1:
        raise ValueError("Set Salad replicas to 1")
    if group.get("autostart_policy") is not False or group.get("scheduled_scaling_enabled") is True:
        raise ValueError("Disable Salad autostart and scheduled scaling")
    if group.get("pending_change"):
        raise ValueError("Apply pending Salad container changes first")
    if network.get("auth") is not True:
        raise ValueError("Enable Salad gateway authentication")
    if dns != cb["endpoint_url"]:
        raise ValueError("Saved endpoint does not match Salad gateway")
    state = (group.get("current_state") or {}).get("status")
    return path, headers, state, cb, keys


def cb_status():
    with vc.db() as con:
        con.execute("BEGIN IMMEDIATE")
        journal = cb_journal(con)
        try:
            path, headers, state, cb, keys = cb_binding(con)
            if journal and journal.get("path") != path:
                raise ValueError("Qualification group mismatch")
            if journal and state in {"running", "deploying"} and not journal.get("observed_active"):
                journal["observed_active"] = True
                cb_save_journal(con, journal)
            if journal and state == "stopped" and journal.get("observed_active"):
                cb_save_journal(con, {})
                journal = {}
            selected = public(con)["selected_config"]
            detail = ""
            ready = False
            if state == "running" and selected == "chatterbox" and not journal.get("stop_intent"):
                try:
                    require_peer_stopped(con, "chatterbox")
                    if cb_ready(cb,keys):
                        if not journal:
                            if not cb_token_verified(cb,keys):
                                raise ValueError("Chatterbox generation API authentication failed")
                            journal={"path":path,"started_at":time.time(),"observed_active":True,"adopted":True}
                            cb_save_journal(con,journal)
                        ready=True
                    else:
                        detail="Waiting for Chatterbox model readiness"
                except (ValueError, requests.RequestException) as exc:
                    detail=str(exc) if isinstance(exc,ValueError) else "Worker verification unavailable"
            elif not journal and state in {"running","deploying"}:
                detail="Select Chatterbox to manage this worker"
            return {"ok": True, "state": "ready" if ready else state, "start_allowed": selected == "chatterbox" and state == "stopped" and not journal,
                    "stop_allowed": bool(journal and state in {"running", "deploying"} and not journal.get("stop_intent")),
                    "idle_remaining": max(0,cb.get("idle_timeout",60)-int(time.time()-journal["idle_since"])) if journal.get("idle_since") else None,
                    "progress": 100 if ready else journal.get("progress"), "reallocations": journal.get("attempts",0),
                    "detail": detail}
        except (ValueError, requests.RequestException) as exc:
            return {"ok": True, "state": "Unverified", "start_allowed": False, "stop_allowed": False,
                    "detail": str(exc) if isinstance(exc, ValueError) else "Salad management unavailable"}


@router.get("/workers/chatterbox/status")
def chatterbox_status(cached: bool = False):
    from status_view import read_status
    return read_status("chatterbox", cb_status, cached)


@router.post("/workers/chatterbox/start")
def chatterbox_start():
    from salad_lifecycle import post
    try:
        with vc.db() as con:
            con.execute("BEGIN IMMEDIATE")
            require_peer_stopped(con, "chatterbox")
            path, headers, state, cb, keys = cb_binding(con)
            if state != "stopped" or cb_journal(con):
                raise ValueError("Start requires confirmed stopped group and no pending session")
            cb_save_journal(con, {"path": path, "started_at": time.time(), "observed_active": False})
        post(path + "/start", headers)
    except (ValueError, requests.RequestException):
        raise HTTPException(409, "Start blocked or unconfirmed. Check both worker states and Salad settings; do not repeat an uncertain start.") from None
    return cb_status()


def cb_stop():
    from salad_lifecycle import post
    with vc.db() as con:
        con.execute("BEGIN IMMEDIATE")
        journal = cb_journal(con)
        path, headers, state, cb, keys = cb_binding(con)
        if not journal or journal.get("path") != path or state not in {"running", "deploying"} or journal.get("stop_intent"):
            raise ValueError("No confirmed active managed Chatterbox session to stop")
        if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone() and con.execute("SELECT 1 FROM jobs WHERE engine='chatterbox' AND status IN ('waiting_worker','processing') LIMIT 1").fetchone():
            raise ValueError("Finish or cancel queued Chatterbox jobs before stopping")
        journal.update(observed_active=True, stop_intent=True)
        cb_save_journal(con, journal)
    post(path + "/stop", headers)


@router.post("/workers/chatterbox/stop")
def chatterbox_stop():
    try:
        cb_stop()
    except (ValueError, requests.RequestException):
        raise HTTPException(409, "Stop blocked or unconfirmed; inspect Salad before retrying.") from None
    return cb_status()


CB_LAST_IDLE_POLL = None


def qualification_tick():
    """Managed worker: verified idle stop and the existing Salad download policy."""
    from salad_lifecycle import get, post, percent
    global CB_LAST_IDLE_POLL
    try:
        with vc.db() as con:
            journal=cb_journal(con)
            if not journal and public(con)["selected_config"]!="chatterbox":
                return
            if not journal and CB_LAST_IDLE_POLL is not None and time.monotonic()-CB_LAST_IDLE_POLL<60:
                return
        status=cb_status()
        CB_LAST_IDLE_POLL=time.monotonic() if status.get("state") in {"stopped","Unverified"} else None
        action=None
        with vc.db() as con:
            con.execute("BEGIN IMMEDIATE")
            journal=cb_journal(con)
            if not journal or journal.get("stop_intent"):
                return
            path, headers, state, cb, keys=cb_binding(con)
            if path!=journal.get("path"):
                return
            now=time.time()
            busy=con.execute("SELECT 1 FROM jobs WHERE engine='chatterbox' AND status IN ('waiting_worker','processing') LIMIT 1").fetchone()
            if state=="running" and (status.get("state")=="ready" or (public(con)["selected_config"]!="chatterbox" and cb_ready(cb,keys))):
                journal["progress"]=100
                journal["attempts"]=0
                if busy:
                    journal.pop("idle_since",None)
                else:
                    since=journal.setdefault("idle_since",now)
                    if now-since>=cb.get("idle_timeout",60):
                        action=("stop",None)
                cb_save_journal(con,journal)
            else:
                journal.pop("idle_since",None)
                if state not in {"running","deploying"}:
                    cb_save_journal(con,journal)
                    return
                items=get(path+"/instances",headers).get("instances")
                if not isinstance(items,list) or len(items)!=1:
                    cb_save_journal(con,journal)
                    return
                item=items[0]
                progress=percent(item.get("pulling_progress"))
                journal["progress"]=progress
                if item.get("state")=="downloading" and item.get("ready") is not True and progress is not None and progress<cb["threshold"] and not con.execute("SELECT 1 FROM jobs WHERE status='processing' LIMIT 1").fetchone():
                    stamp=str(item.get("update_time") or "")
                    when=datetime.fromisoformat(stamp.replace("Z","+00:00"))
                    iid=str(UUID(item["id"]))
                    identity=iid+"/"+str(UUID(item["machine_id"]))+"/"+str(item.get("version"))+"/"+stamp
                    if when.tzinfo is not None and now-when.timestamp()>=cb["timer"] and journal.get("reallocated")!=identity and now>=journal.get("cooldown_until",0):
                        if journal.get("attempts",0)>=3:
                            until=journal.setdefault("cycle_after",now+300)
                            if now>=until:
                                journal["attempts"]=0
                                journal.pop("cycle_after",None)
                        if journal.get("attempts",0)<3:
                            fresh=get(path+"/instances/"+iid,headers)
                            p=percent(fresh.get("pulling_progress"))
                            if all(fresh.get(k)==item.get(k) for k in ("id","machine_id","version","state","update_time")) and fresh.get("ready") is not True and p is not None and p<cb["threshold"]:
                                journal.update(reallocated=identity,attempts=journal.get("attempts",0)+1,cooldown_until=now+30)
                                action=("reallocate",iid)
                cb_save_journal(con,journal)
        if action and action[0]=="stop":
            cb_stop()
        elif action and action[0]=="reallocate":
            post(path+"/instances/"+action[1]+"/reallocate",headers)
    except (ValueError, requests.RequestException, KeyError, TypeError, AttributeError):
        return
