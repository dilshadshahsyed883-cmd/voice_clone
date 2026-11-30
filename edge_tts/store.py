"""SQLite persistence for a single isolated Edge TTS service."""
from __future__ import annotations
import json, math, sqlite3, uuid, secrets, time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from .core import split_script, PRODUCTION_CHUNK
from . import subscriptions as billing
from .groq_byok import migrate as migrate_groq, enqueue as enqueue_groq

ACTIVE = ("queued", "processing")
MAX_ACTIVE = 50
MAX_ACTIVE_PER_OWNER = 10
MAX_HISTORY = 200
AUDIO_TTL_SECONDS = 5 * 60 * 60
LEGACY_OWNER = 'legacy-private-archive'
DEFAULT_PREFS = {"voice_id":"", "favorites":[], "filters":{"gender":"","language":"","country":""}, "only_favorites":False,"rate":0,"pitch":0,"volume":0}

class Conflict(Exception): pass
class Missing(Exception): pass
class Capacity(Exception): pass

def now():
    return datetime.now(timezone.utc).isoformat()

class Store:
    def __init__(self, root: Path, *, account_mode=False, basic_voices=None):
        self.account_mode=account_mode
        self.basic_voices=frozenset(billing.BASIC_VOICES if basic_voices is None else basic_voices)
        self.root = Path(root)
        self.path = self.root / "jobs.sqlite3"
        if self.path.is_symlink():
            raise RuntimeError("Unsafe database path")
        with self.tx() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in ((0, 1, 2, 3, 4, 5, 6, 7) if account_mode else (0, 1, 2)):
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
            if version < 2:
                # No way to prove ownership of previously public records.
                if db.execute("SELECT count(*) FROM jobs WHERE deleted=0 AND status IN ('queued','processing')").fetchone()[0]:
                    raise RuntimeError("Drain legacy jobs before private workspace migration")
                if "owner_id" not in columns:
                    db.execute("ALTER TABLE jobs ADD COLUMN owner_id TEXT NOT NULL DEFAULT 'legacy-private-archive'")
                db.execute("UPDATE jobs SET share_token=NULL WHERE owner_id=?", (LEGACY_OWNER,))
            elif "owner_id" not in columns:
                raise RuntimeError("Private workspace schema incomplete")
            migrate_groq(db)
            db.execute("CREATE INDEX IF NOT EXISTS job_owner ON jobs(owner_id,deleted,created_at)")
            db.execute("CREATE TABLE IF NOT EXISTS workspace_preferences(owner_id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS session_signing(id INTEGER PRIMARY KEY CHECK(id=1), secret BLOB NOT NULL)")
            if version < 2:
                db.execute("INSERT OR IGNORE INTO session_signing VALUES(1,?)",(secrets.token_bytes(32),))
            key=db.execute("SELECT secret FROM session_signing WHERE id=1").fetchone()
            if key is None or not isinstance(key[0],bytes) or len(key[0])!=32:
                raise RuntimeError("Private workspace signing key missing")
            self.session_key=key[0]
            # For already-completed private jobs, exact completion was not
            # recorded previously. Use last update as a conservative fallback.
            if "expires_at" not in columns:
                db.execute("ALTER TABLE jobs ADD COLUMN expires_at INTEGER")
                db.execute("UPDATE jobs SET expires_at=COALESCE(CAST(strftime('%s',updated_at) AS INTEGER),?)+? WHERE status='completed' AND deleted=0 AND owner_id<>?",(int(time.time()),AUDIO_TTL_SECONDS,LEGACY_OWNER))
            db.execute("CREATE INDEX IF NOT EXISTS job_expiry ON jobs(status,deleted,expires_at)")
            # Persistent FIFO of waiting owners, not of all submitted jobs.
            db.execute("CREATE TABLE IF NOT EXISTS owner_turns(ticket INTEGER PRIMARY KEY AUTOINCREMENT, owner_id TEXT UNIQUE NOT NULL)")
            if account_mode:
                from .accounts import migrate
                if version < 3 and db.execute("SELECT count(*) FROM jobs WHERE deleted=0 AND status IN ('queued','processing')").fetchone()[0]:
                    raise RuntimeError("Drain anonymous jobs before account migration")
                migrate(db)
                # Existing anonymous owners are never claimed by new accounts.
                if version < 3:
                    db.execute("UPDATE jobs SET share_token=NULL")
                if version < 4 and db.execute("SELECT count(*) FROM jobs WHERE deleted=0 AND status IN ('queued','processing')").fetchone()[0]:
                    raise RuntimeError("Drain jobs before subscription migration")
                billing.migrate(db)
                from .manual_payments import migrate as migrate_payments
                if db.execute("SELECT 1 FROM account_subscriptions WHERE plan<>'FREE' OR paid_start IS NOT NULL OR paid_end IS NOT NULL LIMIT 1").fetchone():
                    raise RuntimeError("Reconcile staging-only paid entitlements before manual payment migration")
                migrate_payments(db)
                from .rewards import migrate as migrate_rewards
                migrate_rewards(db)
                from .marketing import migrate as migrate_marketing
                migrate_marketing(db)
                db.execute("PRAGMA user_version=7")
            else:
                db.execute("PRAGMA user_version=2")

    @contextmanager
    def tx(self):
        db=sqlite3.connect(self.path, timeout=10)
        db.row_factory=sqlite3.Row
        try:
            db.execute("PRAGMA busy_timeout=10000")
            db.execute("PRAGMA foreign_keys=ON")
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
        for key in ("request_id","share_token","deleted","deleted_at","updated_at","owner_id"):
            result.pop(key,None)
        if not detail: result.pop("script",None)
        return result

    def recover(self):
        with self.tx() as db:
            # No renderer survives process restart. Recover interrupted deletions
            # as tombstones; startup cleanup removes any remaining files.
            cancelled=[r[0] for r in db.execute("SELECT id FROM jobs WHERE deleted=1 AND status='processing'")]
            db.execute("UPDATE jobs SET status='cancelled' WHERE deleted=1 AND status='processing'")
            for id in cancelled:
                if self.account_mode: billing.settle(db,id,False)
                self._rejoin_after_turn(db,id)
            db.execute("UPDATE jobs SET status='queued',error='',updated_at=? WHERE deleted=0 AND owner_id<>? AND status='processing'",(now(),LEGACY_OWNER))

    def get(self, id, *, owner):
        with self.tx() as db:
            row=db.execute("SELECT * FROM jobs WHERE id=? AND owner_id=? AND deleted=0",(id,owner)).fetchone()
            if row is None: raise Missing("Narration not found")
            return dict(row)

    def existing(self, request_id, script, voice_id, rate=0, pitch=0, volume=0, *, owner):
        request_id=owner+":"+request_id
        with self.tx() as db:
            row=db.execute("SELECT * FROM jobs WHERE request_id=? AND owner_id=?",(request_id,owner)).fetchone()
            if row is None: return None
            if row["script"]!=script or row["voice_id"]!=voice_id or (row["rate"],row["pitch"],row["volume"])!=(rate,pitch,volume) or row["deleted"]:
                raise Conflict("Request ID already used")
            return dict(row)

    @staticmethod
    def _check_queue_capacity(db,owner):
        if db.execute("SELECT count(*) FROM jobs WHERE owner_id=? AND deleted=0 AND status IN ('queued','processing')",(owner,)).fetchone()[0]>=MAX_ACTIVE_PER_OWNER:
            raise Capacity("Your queue is full (10 active narrations)")
        if db.execute("SELECT count(*) FROM jobs WHERE deleted=0 AND status IN ('queued','processing')").fetchone()[0]>=MAX_ACTIVE:
            raise Capacity("Global queue is full (50 active narrations)")

    def submit(self, request_id, script, voice, rate=0, pitch=0, volume=0, *, owner):
        with self.tx() as db:
            return self._submit(db,request_id,script,voice,rate,pitch,volume,owner=owner)

    def submit_batch(self, items, *, owner):
        with self.tx() as db:
            if not self.account_mode or not billing.PLANS[billing.effective_plan(db,owner)]["batch"]:
                raise billing.EntitlementError("Batch generation requires Pro")
            return [self._submit(db,*item,owner=owner) for item in items]

    def _submit(self, db, request_id, script, voice, rate, pitch, volume, *, owner):
        request_id=owner+":"+request_id
        old=db.execute("SELECT * FROM jobs WHERE request_id=? AND owner_id=?",(request_id,owner)).fetchone()
        if old:
            if old["script"]!=script or old["voice_id"]!=voice["id"] or (old["rate"],old["pitch"],old["volume"])!=(rate,pitch,volume) or old["deleted"]:
                raise Conflict("Request ID already used")
            return dict(old)
        if db.execute("SELECT count(*) FROM jobs WHERE deleted=0 AND owner_id<>?",(LEGACY_OWNER,)).fetchone()[0]>=MAX_HISTORY:
            raise Capacity("History limit reached; delete old narrations")
        self._check_queue_capacity(db,owner)
        id=uuid.uuid4().hex
        title=" ".join(script.split())[:75] or "Narration"
        stamp=now()
        if self.account_mode:
            billing.reserve(db,owner,id,request_id,len(script),voice["id"],self.basic_voices)
        db.execute("""INSERT INTO jobs(id,request_id,script,title,voice_id,voice_name,status,created_at,updated_at,total_chunks,rate,pitch,volume,owner_id)
                      VALUES(?,?,?,?,?,?,'queued',?,?,?,?,?,?,?)""",
                   (id,request_id,script,title,voice["id"],voice["name"],stamp,stamp,len(split_script(script, PRODUCTION_CHUNK)),rate,pitch,volume,owner))
        enqueue_groq(db,id,owner)
        self._join_turn(db,owner)
        return dict(db.execute("SELECT * FROM jobs WHERE id=?",(id,)).fetchone())

    def subscription(self,owner):
        with self.tx() as db: return billing.summary(db,owner)

    def check_voice(self,owner,voice_id):
        with self.tx() as db: return billing.check_voice(db,owner,voice_id,self.basic_voices)

    def usage_history(self,owner,page,size):
        with self.tx() as db: return billing.usage_history(db,owner,page,size)

    def narration_history(self,owner,page,size):
        with self.tx() as db: return billing.history(db,owner,page,size)

    def delete_archived_history(self,id,owner):
        with self.tx() as db:
            row=db.execute("SELECT 1 FROM narration_metadata WHERE job_id=? AND account_id=?",(id,owner)).fetchone()
            if not row: raise Missing("History record not found")
            if db.execute("SELECT 1 FROM jobs WHERE id=? AND owner_id=? AND deleted=0 AND status='completed' AND expires_at>?",(id,owner,int(time.time()))).fetchone():
                raise Conflict("Delete playable audio from recent history first")
            db.execute("DELETE FROM narration_metadata WHERE job_id=? AND account_id=?",(id,owner))

    @staticmethod
    def _join_turn(db,owner):
        # The current owner joins the back only after its active turn ends.
        if owner!=LEGACY_OWNER and not db.execute("SELECT 1 FROM jobs WHERE owner_id=? AND status='processing' LIMIT 1",(owner,)).fetchone():
            db.execute("INSERT OR IGNORE INTO owner_turns(owner_id) VALUES(?)",(owner,))

    def list(self,page,size,*,owner):
        with self.tx() as db:
            total=db.execute("SELECT count(*) FROM jobs WHERE deleted=0 AND owner_id=?",(owner,)).fetchone()[0]
            pages=max(1,math.ceil(total/size)); page=max(1,min(page,pages))
            rows=db.execute("SELECT * FROM jobs WHERE deleted=0 AND owner_id=? ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?",(owner,size,(page-1)*size)).fetchall()
            return {"items":[self.public(r) for r in rows],"page":page,"pages":pages}

    def active_count(self):
        with self.tx() as db:
            return db.execute("SELECT count(*) FROM jobs WHERE deleted=0 AND status IN ('queued','processing')").fetchone()[0]

    def active_scripts(self):
        with self.tx() as db:
            return [r[0] for r in db.execute("SELECT script FROM jobs WHERE deleted=0 AND status IN ('queued','processing')")]

    def claim(self):
        with self.tx() as db:
            # The single global render slot is enforced atomically in SQLite.
            if db.execute("SELECT 1 FROM jobs WHERE status='processing' LIMIT 1").fetchone():
                return None
            db.execute("""DELETE FROM owner_turns WHERE NOT EXISTS(
                SELECT 1 FROM jobs WHERE owner_id=owner_turns.owner_id AND deleted=0 AND status='queued')""")
            # Rejoin the previous owner at the back, or rebuild missing turns
            # after migration/recovery. Owners already waiting retain tickets.
            db.execute("""INSERT OR IGNORE INTO owner_turns(owner_id)
                SELECT owner_id FROM jobs WHERE deleted=0 AND owner_id<>? AND status='queued'
                GROUP BY owner_id ORDER BY MIN(created_at),owner_id""",(LEGACY_OWNER,))
            if self.account_mode:
                # Bounded ticket bonus prevents starvation of older Free owners.
                candidates=db.execute("""SELECT t.ticket,j.* FROM owner_turns t JOIN jobs j ON j.owner_id=t.owner_id
                    WHERE j.deleted=0 AND j.owner_id<>? AND j.status='queued'
                    ORDER BY t.ticket,j.created_at,j.id""",(LEGACY_OWNER,)).fetchall()
                ranked=[]
                for candidate in candidates:
                    try:
                        plan=billing.effective_plan(db,candidate["owner_id"])
                        if plan=="FREE" and candidate["voice_id"] not in self.basic_voices:
                            raise billing.EntitlementError("Voice requires paid plan")
                    except billing.EntitlementError:
                        db.execute("UPDATE jobs SET status='failed',error='Account or voice unavailable',updated_at=? WHERE id=?",(now(),candidate["id"]))
                        billing.settle(db,candidate["id"],False)
                        continue
                    ranked.append((candidate["ticket"]-billing.PLANS[plan]["priority"],candidate["ticket"],candidate["created_at"],candidate["id"],candidate))
                row=min(ranked,key=lambda item:item[:4])[-1] if ranked else None
            else:
                row=db.execute("""SELECT j.* FROM owner_turns t JOIN jobs j ON j.owner_id=t.owner_id
                    WHERE j.deleted=0 AND j.owner_id<>? AND j.status='queued'
                    ORDER BY t.ticket,j.created_at,j.id LIMIT 1""",(LEGACY_OWNER,)).fetchone()
            if row:
                db.execute("DELETE FROM owner_turns WHERE owner_id=?",(row["owner_id"],))
                db.execute("UPDATE jobs SET status='processing',error='',updated_at=? WHERE id=?",(now(),row["id"]))
                result=dict(row); result.pop("ticket",None)
                return result
            return None

    def progress(self,id,done,total):
        with self.tx() as db:
            db.execute("UPDATE jobs SET completed_chunks=?,total_chunks=?,updated_at=? WHERE id=? AND deleted=0 AND status='processing'",(done,total,now(),id))

    def _rejoin_after_turn(self,db,id):
        row=db.execute("SELECT owner_id FROM jobs WHERE id=?",(id,)).fetchone()
        if row and db.execute("SELECT 1 FROM jobs WHERE owner_id=? AND deleted=0 AND status='queued' LIMIT 1",(row["owner_id"],)).fetchone():
            self._join_turn(db,row["owner_id"])

    def finish(self,id,duration):
        with self.tx() as db:
            eligible=db.execute("SELECT 1 FROM jobs WHERE id=? AND deleted=0 AND status='processing'",(id,)).fetchone()
            if not eligible: return
            ttl=billing.completed(db,id) if self.account_mode else AUDIO_TTL_SECONDS
            changed=db.execute("UPDATE jobs SET status='completed',duration_seconds=?,completed_chunks=total_chunks,error='',updated_at=?,expires_at=? WHERE id=? AND deleted=0 AND status='processing'",(duration,now(),int(time.time())+ttl,id))
            if changed.rowcount: self._rejoin_after_turn(db,id)

    def fail(self,id,message):
        with self.tx() as db:
            changed=db.execute("UPDATE jobs SET status='failed',error=?,updated_at=? WHERE id=? AND deleted=0 AND status='processing'",(message[:500],now(),id))
            if changed.rowcount:
                if self.account_mode: billing.settle(db,id,False)
                self._rejoin_after_turn(db,id)

    def retry(self,id,*,owner):
        with self.tx() as db:
            row=db.execute("SELECT * FROM jobs WHERE id=? AND owner_id=? AND deleted=0",(id,owner)).fetchone()
            if not row: raise Missing("Narration not found")
            if row["status"]!="failed": raise Conflict("Only failed jobs can be retried")
            self._check_queue_capacity(db,owner)
            if self.account_mode:
                billing.reserve(db,owner,id,row["request_id"],len(row["script"]),row["voice_id"],self.basic_voices,retry=True)
            db.execute("UPDATE jobs SET status='queued',error='',updated_at=? WHERE id=?",(now(),id))
            self._join_turn(db,owner)

    def rename(self,id,title,*,owner):
        with self.tx() as db:
            row=db.execute("SELECT status FROM jobs WHERE id=? AND owner_id=? AND deleted=0",(id,owner)).fetchone()
            if not row: raise Missing("Narration not found")
            db.execute("UPDATE jobs SET title=?,updated_at=? WHERE id=? AND owner_id=? AND deleted=0",(title,now(),id,owner))
            if self.account_mode: db.execute("UPDATE narration_metadata SET title=? WHERE job_id=? AND account_id=?",(title,id,owner))

    def delete(self,ids,*,owner):
        with self.tx() as db:
            processing=[]
            # Validate all ownership before mutating any row.
            for id in ids:
                row=db.execute("SELECT status FROM jobs WHERE id=? AND owner_id=? AND deleted=0",(id,owner)).fetchone()
                if not row: raise Missing("Narration not found")
                if row["status"]=="processing": processing.append(id)
                elif self.account_mode: billing.settle(db,id,False)
            if self.account_mode:
                db.executemany("DELETE FROM narration_metadata WHERE job_id=? AND account_id=?",[(id,owner) for id in ids])
            db.executemany("UPDATE jobs SET deleted=1,deleted_at=?,share_token=NULL,script='',title='',error='' WHERE id=? AND owner_id=?",[(now(),id,owner) for id in ids])
            db.execute("""DELETE FROM owner_turns WHERE owner_id=? AND NOT EXISTS(
                SELECT 1 FROM jobs WHERE owner_id=? AND deleted=0 AND status='queued')""",(owner,owner))
            # A processing tombstone holds the global render slot until drained.
            return processing

    def finish_cancel(self,id):
        with self.tx() as db:
            changed=db.execute("UPDATE jobs SET status='cancelled' WHERE id=? AND deleted=1 AND status='processing'",(id,))
            if changed.rowcount:
                if self.account_mode: billing.settle(db,id,False)
                self._rejoin_after_turn(db,id)

    def expire_completed(self, timestamp=None):
        """Atomically hide expired audio and revoke public shares before file cleanup."""
        timestamp=int(time.time() if timestamp is None else timestamp)
        with self.tx() as db:
            if self.account_mode: db.execute("DELETE FROM narration_metadata WHERE expires_at<=?",(timestamp,))
            ids=[r[0] for r in db.execute("SELECT id FROM jobs WHERE deleted=0 AND status='completed' AND owner_id<>? AND expires_at IS NOT NULL AND expires_at<=?",(LEGACY_OWNER,timestamp))]
            db.executemany("UPDATE jobs SET deleted=1,deleted_at=?,share_token=NULL,script='',title='',error='' WHERE id=? AND deleted=0 AND status='completed'",[(now(),id) for id in ids])
            return ids

    def tombstones(self):
        with self.tx() as db:
            return [r[0] for r in db.execute("SELECT id FROM jobs WHERE deleted=1 AND status<>'processing'")]

    def prune_tombstone(self,id):
        with self.tx() as db:
            db.execute("DELETE FROM jobs WHERE id=? AND deleted=1 AND status<>'processing' AND deleted_at < strftime('%Y-%m-%dT%H:%M:%f+00:00','now','-7 days')",(id,))

    def share(self,id,token=None,*,owner):
        with self.tx() as db:
            row=db.execute("SELECT status,share_token FROM jobs WHERE id=? AND owner_id=? AND deleted=0",(id,owner)).fetchone()
            if not row: raise Missing("Narration not found")
            if row["status"]!="completed": raise Conflict("Audio not completed")
            value=(row["share_token"] or token) if token else None
            db.execute("UPDATE jobs SET share_token=? WHERE id=? AND owner_id=?",(value,id,owner))
            return value

    def shared(self,token):
        with self.tx() as db:
            row=db.execute("SELECT * FROM jobs WHERE share_token=? AND owner_id<>? AND deleted=0 AND status='completed'",(token,LEGACY_OWNER)).fetchone()
            if not row: raise Missing("Share link not found")
            return dict(row)

    def preferences(self,*,owner):
        with self.tx() as db:
            row=db.execute("SELECT payload FROM workspace_preferences WHERE owner_id=?",(owner,)).fetchone()
            return {**json.loads(json.dumps(DEFAULT_PREFS)), **(json.loads(row[0]) if row else {})}

    def save_preferences(self,data,*,owner):
        with self.tx() as db:
            db.execute("INSERT INTO workspace_preferences VALUES(?,?) ON CONFLICT(owner_id) DO UPDATE SET payload=excluded.payload",(owner,json.dumps(data,ensure_ascii=False)))
