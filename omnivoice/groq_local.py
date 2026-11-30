"""Standalone adaptation of Edge TTS Groq BYOK: encrypted key, independent queue, timestamp JSON."""
import json
import os
import re
import stat
import secrets
import subprocess
import tempfile
import time
import threading
REFERENCE_LOCK = threading.Lock()
from pathlib import Path
import requests
from cryptography.fernet import Fernet
from fastapi import HTTPException
import voice_clone_api as vc

BASE = "https://api.groq.com/openai/v1"
MODEL = "whisper-large-v3-turbo"
MAX_UPLOAD = 24_000_000
MAX_JSON = 4_000_000

def migrate():
    with vc.db() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS omni_groq_keys(owner TEXT PRIMARY KEY, revision TEXT NOT NULL, encrypted BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS omni_groq_jobs(job_id TEXT PRIMARY KEY REFERENCES jobs(job_id) ON DELETE CASCADE, revision TEXT NOT NULL, state TEXT NOT NULL);
        CREATE TRIGGER IF NOT EXISTS omni_groq_enqueue AFTER INSERT ON jobs WHEN NEW.engine='omnivoice'
        BEGIN
          INSERT INTO omni_groq_jobs SELECT NEW.job_id, revision, 'pending' FROM omni_groq_keys WHERE owner=NEW.owner_username;
        END;
        """)

def cipher():
    path = vc.ROOT/"groq-encryption.key"
    try:
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd,"wb") as f:
            f.write(Fernet.generate_key())
            f.flush()
            os.fsync(f.fileno())
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd,"rb") as f:
        info=os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode&0o077:
            raise RuntimeError("Unsafe Groq encryption key")
        return Fernet(f.read(128))

def client():
    s=requests.Session()
    s.trust_env=False
    return s

def configured(owner):
    with vc.db() as db:
        return bool(db.execute("SELECT 1 FROM omni_groq_keys WHERE owner=?",(owner,)).fetchone())

def save(owner,key):
    if not re.fullmatch(r"gsk_[A-Za-z0-9_-]{20,200}",key):
        raise HTTPException(422,"Enter a valid Groq API key.")
    try:
        with client() as s:
            r=s.get(BASE+"/models/"+MODEL,headers={"Authorization":"Bearer "+key},timeout=15,allow_redirects=False)
        if r.status_code in (401,403,404):
            raise HTTPException(422,"Groq key or transcription model unavailable.")
        if r.status_code!=200:
            raise HTTPException(503,"Groq verification unavailable; retry.")
    except requests.RequestException:
        raise HTTPException(503,"Groq verification unavailable; retry.") from None
    with vc.db() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT OR REPLACE INTO omni_groq_keys VALUES(?,?,?)",(owner,secrets.token_hex(16),cipher().encrypt(key.encode("ascii"))))
        invalidate(db,owner)
    return {"ok":True,"configured":True}

def invalidate(db,owner):
    db.execute("UPDATE omni_groq_jobs SET state='failed' WHERE state IN ('pending','running') AND job_id IN (SELECT job_id FROM jobs WHERE owner_username=?)",(owner,))

def remove(owner):
    with vc.db() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM omni_groq_keys WHERE owner=?",(owner,))
        invalidate(db,owner)
    return {"ok":True,"configured":False}

def claim():
    with vc.db() as db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("""SELECT j.job_id,j.audio_file,k.encrypted FROM omni_groq_jobs g
          JOIN jobs j ON j.job_id=g.job_id JOIN omni_groq_keys k ON k.owner=j.owner_username AND k.revision=g.revision
          WHERE g.state='pending' AND j.status='completed' ORDER BY j.created_at LIMIT 1""").fetchone()
        if row:
            db.execute("UPDATE omni_groq_jobs SET state='running' WHERE job_id=?",(row["job_id"],))
            return dict(row)

def transcript_path(job_id):
    if not re.fullmatch(r"CLJ-[A-Z0-9]{8,32}",job_id):
        raise ValueError("Invalid job ID")
    return vc.AUDIO_DIR/(job_id+".json")

def transcribe(row):
    key=cipher().decrypt(row["encrypted"]).decode("ascii")
    path=vc.AUDIO_DIR/row["audio_file"]
    if path.parent!=vc.AUDIO_DIR or path.is_symlink() or not path.is_file():
        raise ValueError("Audio unavailable")
    # Compress a temporary copy for the Groq upload; original WAV stays untouched.
    with tempfile.TemporaryDirectory(dir=vc.TMP_DIR) as temp:
        upload=Path(temp)/"narration.mp3"
        subprocess.run(["ffmpeg","-nostdin","-v","error","-i",str(path),"-ac","1","-ar","16000","-b:a","48k",str(upload)],check=True,timeout=300,capture_output=True)
        if upload.stat().st_size>MAX_UPLOAD:
            raise ValueError("Audio exceeds Groq upload limit")
        with client() as s, upload.open("rb") as f:
            r=s.post(BASE+"/audio/transcriptions",headers={"Authorization":"Bearer "+key},
                     files=[("file",("narration.mp3",f,"audio/mpeg")),("model",(None,MODEL)),("response_format",(None,"verbose_json")),("timestamp_granularities[]",(None,"word")),("timestamp_granularities[]",(None,"segment"))],
                     timeout=(10,120),allow_redirects=False)
        if r.status_code!=200 or len(r.content)>MAX_JSON:
            raise ValueError("Transcription failed")
        data=r.json()
        if not isinstance(data,dict) or not isinstance(data.get("words"),list) or not isinstance(data.get("segments"),list):
            raise ValueError("Timestamp response missing")
        return json.dumps(data,ensure_ascii=False,allow_nan=False).encode("utf-8")

def finish(id,payload):
    with vc.db() as db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("""SELECT 1 FROM omni_groq_jobs g JOIN jobs j ON j.job_id=g.job_id
          JOIN omni_groq_keys k ON k.owner=j.owner_username AND k.revision=g.revision
          WHERE g.job_id=? AND g.state='running' AND j.status='completed'""",(id,)).fetchone()
        if not row:
            return
        if payload is None:
            db.execute("UPDATE omni_groq_jobs SET state='failed' WHERE job_id=?",(id,))
            return
        target=transcript_path(id)
        tmp=target.with_name(target.name+".partial")
        try:
            tmp.unlink(missing_ok=True)
            with tmp.open("xb") as f:
                f.write(payload)
            os.replace(tmp,target)
            db.execute("UPDATE omni_groq_jobs SET state='completed' WHERE job_id=?",(id,))
        finally:
            tmp.unlink(missing_ok=True)

def main():
    from process_lock import acquire
    lock=acquire(vc.ROOT,"groq")
    vc.init_storage()
    migrate()
    with vc.db() as db:
        db.execute("UPDATE omni_groq_jobs SET state='failed' WHERE state='running'")
    while True:
        row=claim()
        if not row:
            time.sleep(1)
            continue
        try:
            finish(row["job_id"],transcribe(row))
        except Exception:
            finish(row["job_id"],None)

if __name__=="__main__":
    main()

def reference_text(owner,raw,filename,language):
    """Consent-gated short reference transcription, independent of GPU."""
    with vc.db() as db:
        row=db.execute("SELECT encrypted FROM omni_groq_keys WHERE owner=?",(owner,)).fetchone()
    if not row:
        raise HTTPException(409,"Configure Groq in Production settings")
    if not raw or len(raw)>vc.MAX_SAMPLE_BYTES or Path(filename).suffix.lower().lstrip(".") not in vc.ALLOWED_SAMPLE_EXTS:
        raise HTTPException(400,"Invalid reference audio or exceeds 12 MB")
    if not REFERENCE_LOCK.acquire(blocking=False):
        raise HTTPException(429,"Reference transcription busy")
    try:
        with tempfile.TemporaryDirectory(dir=vc.TMP_DIR) as tmp:
            src=Path(tmp)/("reference"+Path(filename).suffix.lower())
            src.write_bytes(raw)
            upload=Path(tmp)/"reference.mp3"
            subprocess.run(["ffmpeg","-nostdin","-v","error","-i",str(src),"-vn","-t","121","-ac","1","-ar","16000","-b:a","48k",str(upload)],check=True,timeout=90,capture_output=True)
            duration=vc._probe_duration(upload)
            if not 2<=duration<=120:
                raise HTTPException(400,"Reference audio must be between 2 and 120 seconds")
            key=cipher().decrypt(row["encrypted"]).decode("ascii")
            with client() as s, upload.open("rb") as f:
                r=s.post(BASE+"/audio/transcriptions",headers={"Authorization":"Bearer "+key},files=[("file",("reference.mp3",f,"audio/mpeg")),("model",(None,MODEL)),("language",(None,language)),("response_format",(None,"json"))],timeout=(10,120),allow_redirects=False)
            if r.status_code!=200 or len(r.content)>MAX_JSON:
                raise HTTPException(502,"Groq reference transcription failed")
            data=r.json()
            text=data.get("text","").strip() if isinstance(data,dict) and isinstance(data.get("text"),str) else ""
            if not text or len(text)>3000:
                raise HTTPException(422,"Reference transcript empty or exceeds 3000 characters")
            return text
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(502,"Reference transcription unavailable") from None
    finally:
        REFERENCE_LOCK.release()
