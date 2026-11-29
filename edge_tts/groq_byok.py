"""Private, per-workspace Groq credentials and independent transcription queue."""
import asyncio
import json
import os
import re
import secrets
import stat
import time
from pathlib import Path

import httpx
from cryptography.fernet import Fernet
from fastapi import HTTPException

BASE = "https://api.groq.com/openai/v1"
MODEL = "whisper-large-v3-turbo"
MAX_UPLOAD = 24_000_000
MAX_JSON = 4_000_000

def migrate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS groq_keys(
        owner_id TEXT PRIMARY KEY, revision TEXT NOT NULL, encrypted BLOB NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS groq_jobs(
        job_id TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
        revision TEXT NOT NULL, state TEXT NOT NULL)""")

def enqueue(db, job_id, owner):
    db.execute("""INSERT INTO groq_jobs(job_id,revision,state)
        SELECT ?,revision,'pending' FROM groq_keys WHERE owner_id=?""",(job_id,owner))

class Groq:
    def __init__(self, store, root, out):
        self.store, self.out = store, out
        path = Path(root)/"groq-encryption.key"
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
            self.cipher=Fernet(f.read(128))
        self.verify_lock=asyncio.Lock()
        with store.tx() as db:
            # Never silently repeat a possibly billed request after a crash.
            db.execute("UPDATE groq_jobs SET state='failed' WHERE state='running'")

    def status(self, owner):
        with self.store.tx() as db:
            return {"configured":bool(db.execute("SELECT 1 FROM groq_keys WHERE owner_id=?",(owner,)).fetchone())}

    async def save(self, owner, key):
        if not re.fullmatch(r"gsk_[A-Za-z0-9_-]{20,200}",key):
            raise HTTPException(422,"Enter a valid Groq API key.")
        if self.verify_lock.locked():
            raise HTTPException(429,"Verification busy; try again.")
        async with self.verify_lock:
            try:
                async with httpx.AsyncClient(timeout=15,trust_env=False,follow_redirects=False) as client:
                    r=await client.get(BASE+"/models/"+MODEL,headers={"Authorization":"Bearer "+key})
                if r.status_code in (401,403,404):
                    raise HTTPException(422,"Groq key or transcription model unavailable.")
                if r.status_code!=200:
                    raise HTTPException(503,"Groq verification unavailable; retry.")
            except httpx.HTTPError:
                raise HTTPException(503,"Groq verification unavailable; retry.") from None
            encrypted=self.cipher.encrypt(key.encode("ascii"))
            with self.store.tx() as db:
                db.execute("""INSERT INTO groq_keys VALUES(?,?,?)
                    ON CONFLICT(owner_id) DO UPDATE SET revision=excluded.revision,encrypted=excluded.encrypted""",
                    (owner,secrets.token_hex(16),encrypted))
                self.invalidate(db,owner)
        return {"configured":True}

    def invalidate(self,db,owner):
        db.execute("""UPDATE groq_jobs SET state='failed' WHERE state IN ('pending','running')
            AND job_id IN (SELECT id FROM jobs WHERE owner_id=?)""",(owner,))

    def remove(self,owner):
        with self.store.tx() as db:
            db.execute("DELETE FROM groq_keys WHERE owner_id=?",(owner,))
            self.invalidate(db,owner)

    def job_state(self,id):
        with self.store.tx() as db:
            row=db.execute("SELECT state FROM groq_jobs WHERE job_id=?",(id,)).fetchone()
            return row[0] if row else "disabled"

    def claim(self):
        with self.store.tx() as db:
            row=db.execute("""SELECT g.job_id,g.revision,k.encrypted,j.duration_seconds
                FROM groq_jobs g JOIN jobs j ON j.id=g.job_id
                JOIN groq_keys k ON k.owner_id=j.owner_id AND k.revision=g.revision
                WHERE g.state='pending' AND j.deleted=0 AND j.status='completed'
                AND j.expires_at>? ORDER BY j.created_at LIMIT 1""",(int(time.time()),)).fetchone()
            if row:
                db.execute("UPDATE groq_jobs SET state='running' WHERE job_id=?",(row["job_id"],))
                return dict(row)

    def finish(self,id,payload):
        with self.store.tx() as db:
            row=db.execute("""SELECT 1 FROM groq_jobs g JOIN jobs j ON j.id=g.job_id
                JOIN groq_keys k ON k.owner_id=j.owner_id AND k.revision=g.revision
                WHERE g.job_id=? AND g.state='running' AND j.deleted=0
                AND j.status='completed' AND j.expires_at>?""",(id,int(time.time()))).fetchone()
            if not row:
                return
            if payload is None:
                db.execute("UPDATE groq_jobs SET state='failed' WHERE job_id=?",(id,))
                return
            target=self.out/(id+".json")
            temp=self.out/(id+".partial.json")
            try:
                if target.is_symlink() or temp.is_symlink():
                    raise RuntimeError("Unsafe transcript path")
                with temp.open("xb") as f:
                    f.write(payload)
                os.replace(temp,target)
                db.execute("UPDATE groq_jobs SET state='completed' WHERE job_id=?",(id,))
            finally:
                temp.unlink(missing_ok=True)

    async def transcribe(self,row):
        key=self.cipher.decrypt(row["encrypted"]).decode("ascii")
        path=self.out/(row["job_id"]+".mp3")
        if path.is_symlink() or not path.is_file() or path.stat().st_size>MAX_UPLOAD:
            raise ValueError("Audio exceeds upload limit or is missing")
        async with httpx.AsyncClient(timeout=httpx.Timeout(120,connect=10),trust_env=False,follow_redirects=False) as client:
            with path.open("rb") as f:
                r=await client.post(BASE+"/audio/transcriptions",headers={"Authorization":"Bearer "+key},
                    files=[("file",("narration.mp3",f,"audio/mpeg")),
                           ("model",(None,MODEL)),("response_format",(None,"verbose_json")),
                           ("timestamp_granularities[]",(None,"word")),
                           ("timestamp_granularities[]",(None,"segment"))])
            if r.status_code!=200 or len(r.content)>MAX_JSON:
                raise ValueError("Transcription failed")
            data=r.json()
            if not isinstance(data,dict) or not isinstance(data.get("words"),list) or not isinstance(data.get("segments"),list):
                raise ValueError("Timestamp response missing")
            return json.dumps(data,ensure_ascii=False,allow_nan=False).encode("utf-8")

    async def worker(self,stop):
        while not stop.is_set():
            row=self.claim()
            if not row:
                try:
                    await asyncio.wait_for(stop.wait(),timeout=1)
                except asyncio.TimeoutError:
                    pass
                continue
            try:
                payload=await self.transcribe(row)
                self.finish(row["job_id"],payload)
            except asyncio.CancelledError:
                self.finish(row["job_id"],None)
                raise
            except Exception:
                # Never log upstream bodies, request headers or API credentials.
                self.finish(row["job_id"],None)
