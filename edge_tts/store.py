"""SQLite persistence for a single isolated Edge TTS service."""
from __future__ import annotations
import json, math, sqlite3, uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from .core import split_script, PRODUCTION_CHUNK

ACTIVE = ("queued", "processing")
MAX_ACTIVE = 20
MAX_HISTORY = 200
DEFAULT_PREFS = {"voice_id":"", "favorites":[], "filters":{"gender":"","language":"","country":""}, "only_favorites":False,"rate":0,"pitch":0,"volume":0}

class Conflict(Exception): pass
class Missing(Exception): pass
class Capacity(Exception): pass

def now():
    return datetime.now(timezone.utc).isoformat()

class Store:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.path = self.root / "jobs.sqlite3"
        if self.path.is_symlink():
            raise RuntimeError("Unsafe database path")
        with self.tx() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1):
                raise RuntimeError("Unsupported Edge database schema")
            db.execute("""CREATE TABLE IF NOT EXISTS jobs(
                id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL,
                script TEXT NOT NULL, title TEXT NOT NULL, voice_id TEXT NOT NULL,
                voice_name TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL, total_chunks INTEGER NOT NULL,
                completed_chunks INTEGER NOT NULL DEFAULT 0,
                duration_seconds REAL NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '',
                share_token TEXT UNIQUE, deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT)""")
            # Additive migration keeps existing rows and the v1 database readable.
            columns={r[1] for r in db.execute("PRAGMA table_info(jobs)")}
            for name in ("rate","pitch","volume"):
                if name not in columns:
                    db.execute(f"ALTER TABLE jobs ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0")
            db.execute("CREATE INDEX IF NOT EXISTS job_queue ON jobs(deleted,status,created_at)")
            db.execute("CREATE TABLE IF NOT EXISTS preferences(id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)")
            db.execute("PRAGMA user_version=1")

    @contextmanager
    def tx(self):
        db=sqlite3.connect(self.path, timeout=10)
        db.row_factory=sqlite3.Row
        try:
            db.execute("PRAGMA busy_timeout=10000")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def public(row, detail=False):
        result=dict(row)
        for key in ("request_id","share_token","deleted","deleted_at","updated_at"):
            result.pop(key,None)
        if not detail: result.pop("script",None)
        return result

    def recover(self):
        with self.tx() as db:
            db.execute("UPDATE jobs SET status='queued',error='',updated_at=? WHERE deleted=0 AND status='processing'",(now(),))

    def get(self, id):
        with self.tx() as db:
            row=db.execute("SELECT * FROM jobs WHERE id=? AND deleted=0",(id,)).fetchone()
            if row is None: raise Missing("Narration not found")
            return dict(row)

    def existing(self, request_id, script, voice_id, rate=0, pitch=0, volume=0):
        with self.tx() as db:
            row=db.execute("SELECT * FROM jobs WHERE request_id=?",(request_id,)).fetchone()
            if row is None: return None
            if row["script"]!=script or row["voice_id"]!=voice_id or (row["rate"],row["pitch"],row["volume"])!=(rate,pitch,volume) or row["deleted"]:
                raise Conflict("Request ID already used")
            return dict(row)

    def submit(self, request_id, script, voice, rate=0, pitch=0, volume=0):
        with self.tx() as db:
            old=db.execute("SELECT * FROM jobs WHERE request_id=?",(request_id,)).fetchone()
            if old:
                if old["script"]!=script or old["voice_id"]!=voice["id"] or (old["rate"],old["pitch"],old["volume"])!=(rate,pitch,volume) or old["deleted"]:
                    raise Conflict("Request ID already used")
                return dict(old)
            if db.execute("SELECT count(*) FROM jobs WHERE deleted=0").fetchone()[0]>=MAX_HISTORY:
                raise Capacity("History limit reached; delete old narrations")
            if db.execute("SELECT count(*) FROM jobs WHERE deleted=0 AND status IN ('queued','processing')").fetchone()[0]>=MAX_ACTIVE:
                raise Capacity("Queue is full")
            id=uuid.uuid4().hex
            title=" ".join(script.split())[:75] or "Narration"
            stamp=now()
            db.execute("""INSERT INTO jobs(id,request_id,script,title,voice_id,voice_name,status,created_at,updated_at,total_chunks,rate,pitch,volume)
                          VALUES(?,?,?,?,?,?,'queued',?,?,?,?,?,?)""",
                       (id,request_id,script,title,voice["id"],voice["name"],stamp,stamp,len(split_script(script, PRODUCTION_CHUNK)),rate,pitch,volume))
            return dict(db.execute("SELECT * FROM jobs WHERE id=?",(id,)).fetchone())

    def list(self,page,size):
        with self.tx() as db:
            total=db.execute("SELECT count(*) FROM jobs WHERE deleted=0").fetchone()[0]
            pages=max(1,math.ceil(total/size)); page=max(1,min(page,pages))
            rows=db.execute("SELECT * FROM jobs WHERE deleted=0 ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?",(size,(page-1)*size)).fetchall()
            return {"items":[self.public(r) for r in rows],"page":page,"pages":pages}

    def active_count(self):
        with self.tx() as db:
            return db.execute("SELECT count(*) FROM jobs WHERE deleted=0 AND status IN ('queued','processing')").fetchone()[0]

    def active_scripts(self):
        with self.tx() as db:
            return [r[0] for r in db.execute("SELECT script FROM jobs WHERE deleted=0 AND status IN ('queued','processing')")]

    def claim(self):
        with self.tx() as db:
            row=db.execute("SELECT * FROM jobs WHERE deleted=0 AND status='queued' ORDER BY created_at,id LIMIT 1").fetchone()
            if row:
                db.execute("UPDATE jobs SET status='processing',error='',updated_at=? WHERE id=?",(now(),row["id"]))
                return dict(row)
            return None

    def progress(self,id,done,total):
        with self.tx() as db:
            db.execute("UPDATE jobs SET completed_chunks=?,total_chunks=?,updated_at=? WHERE id=? AND status='processing'",(done,total,now(),id))

    def finish(self,id,duration):
        with self.tx() as db:
            db.execute("UPDATE jobs SET status='completed',duration_seconds=?,completed_chunks=total_chunks,error='',updated_at=? WHERE id=? AND status='processing'",(duration,now(),id))

    def fail(self,id,message):
        with self.tx() as db:
            db.execute("UPDATE jobs SET status='failed',error=?,updated_at=? WHERE id=? AND status='processing'",(message[:500],now(),id))

    def retry(self,id):
        with self.tx() as db:
            row=db.execute("SELECT status FROM jobs WHERE id=? AND deleted=0",(id,)).fetchone()
            if not row: raise Missing("Narration not found")
            if row["status"]!="failed": raise Conflict("Only failed jobs can be retried")
            if db.execute("SELECT count(*) FROM jobs WHERE deleted=0 AND status IN ('queued','processing')").fetchone()[0]>=MAX_ACTIVE:
                raise Capacity("Queue is full")
            db.execute("UPDATE jobs SET status='queued',error='',updated_at=? WHERE id=?",(now(),id))

    def rename(self,id,title):
        with self.tx() as db:
            row=db.execute("SELECT status FROM jobs WHERE id=? AND deleted=0",(id,)).fetchone()
            if not row: raise Missing("Narration not found")
            if row["status"]!="completed": raise Conflict("Only completed jobs can be renamed")
            db.execute("UPDATE jobs SET title=?,updated_at=? WHERE id=?",(title,now(),id))

    def delete(self,ids):
        with self.tx() as db:
            for id in ids:
                row=db.execute("SELECT status FROM jobs WHERE id=? AND deleted=0",(id,)).fetchone()
                if not row: raise Missing("Narration not found")
                if row["status"] in ACTIVE: raise Conflict("Active jobs cannot be deleted")
            db.executemany("UPDATE jobs SET deleted=1,deleted_at=?,share_token=NULL,script='',title='',error='' WHERE id=?",[(now(),id) for id in ids])

    def tombstones(self):
        with self.tx() as db:
            return [r[0] for r in db.execute("SELECT id FROM jobs WHERE deleted=1")]

    def prune_tombstone(self,id):
        with self.tx() as db:
            db.execute("DELETE FROM jobs WHERE id=? AND deleted=1 AND deleted_at < strftime('%Y-%m-%dT%H:%M:%f+00:00','now','-7 days')",(id,))

    def share(self,id,token=None):
        with self.tx() as db:
            row=db.execute("SELECT status,share_token FROM jobs WHERE id=? AND deleted=0",(id,)).fetchone()
            if not row: raise Missing("Narration not found")
            if row["status"]!="completed": raise Conflict("Audio not completed")
            value=(row["share_token"] or token) if token else None
            db.execute("UPDATE jobs SET share_token=? WHERE id=?",(value,id))
            return value

    def shared(self,token):
        with self.tx() as db:
            row=db.execute("SELECT * FROM jobs WHERE share_token=? AND deleted=0 AND status='completed'",(token,)).fetchone()
            if not row: raise Missing("Share link not found")
            return dict(row)

    def preferences(self):
        with self.tx() as db:
            row=db.execute("SELECT payload FROM preferences WHERE id=1").fetchone()
            return {**json.loads(json.dumps(DEFAULT_PREFS)), **(json.loads(row[0]) if row else {})}

    def save_preferences(self,data):
        with self.tx() as db:
            db.execute("INSERT INTO preferences VALUES(1,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",(json.dumps(data,ensure_ascii=False),))
