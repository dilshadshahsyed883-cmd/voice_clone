"""Manual start, guarded idle stop and download reallocation for one dedicated worker."""
import os, re, time, json, math, logging
from datetime import datetime
from uuid import UUID
import requests
from voice_clone_api import db, effective_omnivoice_config, _read_secret, omnivoice_salad_key_file, omnivoice_worker_health

API="https://api.salad.com/api/public"
LAST_POLL=0
LOG=logging.getLogger(__name__)
# Approved immutable runtime images, derived from successful GHCR build evidence.
APPROVED_IMAGES={
    "ghcr.io/dilshadshahsyed883-cmd/voice_clone@sha256:b6369a243e1f8bc8e8c43f4c55f6eb7d4399d9b85aaf1ded248c3c4eb78aad22": "OmniVoice v0.1.4 (English-first)",
}


def settings(con=None):
    if con is None:
        with db() as connection:
            return settings(connection)
    con.execute("CREATE TABLE IF NOT EXISTS omni_gpu_settings (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)")
    row=con.execute("SELECT value FROM omni_gpu_settings WHERE id=1").fetchone()
    if row: return json.loads(row[0])
    return {"organization":os.environ.get("OMNI_SALAD_ORGANIZATION",""),"project":os.environ.get("OMNI_SALAD_PROJECT",""),"group":os.environ.get("OMNI_SALAD_CONTAINER_GROUP",""),"image":os.environ.get("OMNI_SALAD_IMAGE",""),"endpoint":os.environ.get("OMNI_SALAD_ENDPOINT","").rstrip("/"),"dedicated":os.environ.get("OMNI_SALAD_DEDICATED")=="1","exclusive":os.environ.get("OMNI_SALAD_EXCLUSIVE")=="1","threshold":8,"timer":20}

def group_path(cfg=None):
    cfg=settings() if cfg is None else cfg
    if not cfg["dedicated"]: return ""
    names=[cfg[k] for k in ("organization","project","group")]
    if not all(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}",n) for n in names): return ""
    return "/organizations/{}/projects/{}/containers/{}".format(*names)

def record(con):
    con.execute("CREATE TABLE IF NOT EXISTS omni_gpu_lifecycle (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)")
    r=con.execute("SELECT value FROM omni_gpu_lifecycle WHERE id=1").fetchone()
    return json.loads(r[0]) if r else {}

def save(con,r):
    con.execute("INSERT OR REPLACE INTO omni_gpu_lifecycle VALUES(1,?)",(json.dumps(r),))

def identity(cfg):
    path=group_path(cfg)
    endpoint=str(effective_omnivoice_config().get("endpoint_url") or "").rstrip("/")
    key=_read_secret(omnivoice_salad_key_file())
    if not path or not endpoint or cfg["endpoint"]!=endpoint or not key:
        raise ValueError("Dedicated group, matching endpoint and Salad API key required")
    return path,{"Salad-Api-Key":key,"Accept":"application/json","Cache-Control":"no-cache"}

def binding(cfg=None):
    cfg=settings() if cfg is None else cfg
    path,headers=identity(cfg)
    image=cfg["image"]
    if not re.fullmatch(r".+@sha256:[a-f0-9]{64}",image):
        raise ValueError("Verified image required; verify and save lifecycle settings")
    return path,image,headers

def get(path,headers):
    r=requests.get(API+path,headers=headers,timeout=(3,8),allow_redirects=False)
    if r.status_code!=200: raise ValueError("Salad status unavailable")
    return r.json()

def verified_group(path,image,headers):
    g=get(path,headers)
    if type(g.get("replicas")) is not int or g["replicas"]!=1 or g.get("autostart_policy") is not False or g.get("pending_change") or g.get("container",{}).get("image")!=image:
        raise ValueError("Dedicated group verification failed")
    return g.get("current_state",{}).get("status")

def post(path,headers):
    r=requests.post(API+path,headers=headers,timeout=(3,8),allow_redirects=False)
    if r.status_code not in (200,202,204): raise ValueError("Salad mutation not confirmed")

def status():
    with db() as con:
        r=record(con)
        cfg=settings(con)
    try:
        binding(cfg)
        configured=True
    except ValueError: configured=False
    return {"ok":True,"configured":configured,"state":r.get("state","unknown"),"detail":r.get("detail",""),"manual_start":True,"auto_stop":cfg["exclusive"],"image_version":next((v for k,v in APPROVED_IMAGES.items() if cfg["image"].split("@")[-1]==k.split("@")[-1]),"Previously pinned image" if cfg["image"] else ""),"settings":cfg,"progress":r.get("progress"),"idle_remaining":max(0,60-int(time.time()-r["idle_since"])) if r.get("idle_since") else None,"reallocations":r.get("attempts",0)}

def manual_start():
    from worker_registry import require_peer_stopped
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        require_peer_stopped(con, "omnivoice")
        cfg=settings(con)
        path,image,headers=binding(cfg)
        r=record(con)
        state=verified_group(path,image,headers)
        if state!="stopped" or r.get("intent")=="start":
            raise ValueError("Start requires confirmed stopped group and no outstanding start")
        # A confirmed stopped group establishes a fresh exclusive session.
        r={"group":path,"state":"starting","intent":"start","exclusive":cfg["exclusive"],"attempts":0}
        save(con,r)
    post(path+"/start",headers)
    return status()

def before_claim(con):
    cfg=settings(con)
    if not group_path(cfg): return True
    r=record(con)
    if r.get("group")!=group_path(cfg) or r.get("state")!="ready" or r.get("intent") or r.get("uncertain") or time.time()-r.get("ready_at",0)>30: return False
    r["uncertain"]=True
    r.pop("idle_since",None)
    save(con,r)
    return True

def completed(con):
    if not group_path(settings(con)): return
    r=record(con)
    r["uncertain"]=False
    save(con,r)

def busy(con):
    return con.execute("SELECT 1 FROM jobs WHERE engine='omnivoice' AND status IN ('waiting_worker','processing') LIMIT 1").fetchone() is not None

def percent(v):
    if type(v) not in (float,int) or not math.isfinite(v) or not 0<=v<=100: return None
    return v*100 if v<=1 else v

def tick():
    global LAST_POLL
    now=time.time()
    if not group_path() or time.monotonic()-LAST_POLL<5: return
    LAST_POLL=time.monotonic()
    try:
        with db() as con:
            con.execute("BEGIN IMMEDIATE")
            cfg=settings(con)
            path,image,headers=binding(cfg)
            r=record(con)
            state=verified_group(path,image,headers)
            if r.get("group")!=path: r={"group":path}
            if state=="stopped":
                if r.get("intent")=="start":
                    r.update(state="starting",detail="Awaiting start confirmation")
                else: r={"group":path,"state":"stopped"}
                save(con,r);return
            if state not in ("running","deploying"):
                r.update(state=str(state),detail="Awaiting group")
                r.pop("idle_since",None);save(con,r);return
            if r.get("intent")=="stop":
                r.update(state="stopping",detail="Awaiting stop confirmation");save(con,r);return
            r.pop("intent",None)
            items=get(path+"/instances",headers).get("instances")
            if not isinstance(items,list) or len(items)!=1:
                r.update(state="allocating",detail="Awaiting one instance");r.pop("idle_since",None);save(con,r);return
            i=items[0];iid=str(UUID(i["id"]));machine=str(UUID(i["machine_id"]))
            stage=i.get("state")
            if stage=="running" and i.get("ready") is True and omnivoice_worker_health(timeout_seconds=5)[0]:
                r.update(state="ready",detail="",attempts=0,ready_at=now,progress=100)
                r.pop("cooldown_until",None)
                if busy(con) or r.get("uncertain") or not r.get("exclusive") or not cfg["exclusive"]:
                    r.pop("idle_since",None);save(con,r);return
                since=r.setdefault("idle_since",now)
                if now-since<60: save(con,r);return
                # Hold the write transaction through the final readiness check and
                # journal the stop before POST. New queue entries cannot be claimed.
                if verified_group(path,image,headers)!="running" or busy(con): save(con,r);return
                r.update(intent="stop",state="stopping",detail="60 seconds idle")
                save(con,r);con.commit()
                post(path+"/stop",headers);return
            r.pop("idle_since",None)
            r.update(state=str(stage),detail="Awaiting model readiness")
            if stage!="downloading" or i.get("ready") is True or r.get("uncertain") or con.execute("SELECT 1 FROM jobs WHERE status='processing' LIMIT 1").fetchone():
                save(con,r);return
            transition=i.get("update_time")
            stamp=datetime.fromisoformat(transition.replace("Z","+00:00"))
            if stamp.tzinfo is None or not cfg["timer"]<=now-stamp.timestamp(): save(con,r);return
            p=percent(i.get("pulling_progress"))
            r["progress"]=p
            action=iid+"/"+machine+"/"+str(i.get("version"))+"/"+transition
            if p is None or p>=cfg["threshold"] or r.get("reallocated")==action or now<r.get("cooldown_until",0): save(con,r);return
            if r.get("attempts",0)>=3:
                until=r.setdefault("cycle_after",now+300)
                if now<until: r["detail"]="Reallocation cooldown";save(con,r);return
                r["attempts"]=0;r.pop("cycle_after",None)
            fresh=get(path+"/instances/"+iid,headers)
            if any(fresh.get(k)!=i.get(k) for k in ("id","machine_id","version","update_time","state")) or fresh.get("ready") is True or percent(fresh.get("pulling_progress")) is None or percent(fresh.get("pulling_progress"))>=cfg["threshold"]:
                save(con,r);return
            r.update(reallocated=action,attempts=r.get("attempts",0)+1,cooldown_until=now+30,detail="Reallocating slow image download")
            save(con,r);con.commit()
            post(path+"/instances/"+iid+"/reallocate",headers)
    except (requests.RequestException,ValueError,TypeError,KeyError,AttributeError) as exc:
        LOG.warning("GPU lifecycle state unavailable: %s",type(exc).__name__)
        with db() as con:
            con.execute("BEGIN IMMEDIATE")
            r=record(con)
            r.pop("idle_since",None)
            r["ready_at"]=0
            r["detail"]="Management state unavailable; actions blocked"
            save(con,r)

def configure(values):
    """Save only verified stopped dedicated groups; never changes Salad itself."""
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        previous=settings(con)
        r=record(con)
        if con.execute("SELECT 1 FROM jobs WHERE status='processing' LIMIT 1").fetchone() or r.get("uncertain") or r.get("intent"):
            raise ValueError("Finish active work and reconcile pending GPU operations first")
        endpoint=str(effective_omnivoice_config().get("endpoint_url") or "").rstrip("/")
        cfg={**values,"endpoint":endpoint,"dedicated":True}
        path,headers=identity(cfg)
        # Do not switch away from an existing active worker.
        if group_path(previous):
            old_path,old_image,old_headers=binding(previous)
            if old_path!=path and verified_group(old_path,old_image,old_headers)!="stopped":
                raise ValueError("Previous worker must be stopped")
        g=get(path,headers)
        image=str((g.get("container") or {}).get("image") or "")
        # Only accept an immutable published, approved OmniVoice runtime.
        # Canonicalize the optional version tag when Salad reports tag@digest.
        match=re.fullmatch(r"(ghcr\.io/dilshadshahsyed883-cmd/voice_clone)(?::[a-zA-Z0-9_.-]+)?(@sha256:[a-f0-9]{64})",image)
        if not match or match.group(1)+match.group(2) not in APPROVED_IMAGES:
            raise ValueError("Installed image is not an approved digest-pinned OmniVoice runtime")
        cfg["image"]=image
        dns=str((g.get("networking") or {}).get("dns") or "").rstrip("/")
        if dns and not dns.startswith("https://"): dns="https://"+dns
        if dns!=endpoint or (g.get("networking") or {}).get("auth") is not True:
            raise ValueError("Salad gateway must match saved endpoint and require authentication")
        if verified_group(path,image,headers)!="stopped":
            raise ValueError("Group must be stopped, one replica, auto-start disabled and image digest must match")
        con.execute("INSERT OR REPLACE INTO omni_gpu_settings VALUES(1,?)",(json.dumps(cfg),))
        save(con,{"group":path,"state":"stopped","detail":"Verified dedicated group","attempts":0})
    return status()
