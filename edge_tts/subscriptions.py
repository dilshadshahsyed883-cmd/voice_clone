"""Phase 02 entitlement and usage accounting. No payment gateway or public plan mutation."""
from __future__ import annotations
import calendar
from datetime import datetime, timezone
import time

PLANS = {
    "FREE": {"price_pkr":0, "quota":20000, "priority":0, "audio_hours":5, "history_days":0, "batch":False},
    "PLUS": {"price_pkr":500, "quota":200000, "priority":4, "audio_hours":24, "history_days":30, "batch":False},
    "PRO": {"price_pkr":1500, "quota":None, "priority":8, "audio_hours":72, "history_days":90, "batch":True},
}
BASIC_VOICES = frozenset(("en-US-AriaNeural","en-US-GuyNeural","ur-PK-UzmaNeural","ur-PK-AsadNeural",
                          "hi-IN-SwaraNeural","hi-IN-MadhurNeural"))
# Pro has no monthly cap; rolling admission brake limits abuse of the shared worker.
PRO_24H_ADMISSION = 1000000

class EntitlementError(Exception): pass
class QuotaExceeded(Exception): pass

def timestamp():
    return int(time.time())

def migrate(db):
    columns={r[1] for r in db.execute("PRAGMA table_info(account_subscriptions)")}
    for name in ("paid_start","paid_end"):
        if name not in columns:
            db.execute(f"ALTER TABLE account_subscriptions ADD COLUMN {name} INTEGER")
    for statement in (
        """CREATE TABLE IF NOT EXISTS billing_cycles(
        account_id TEXT NOT NULL REFERENCES accounts(id), start_at INTEGER NOT NULL,
        end_at INTEGER NOT NULL CHECK(end_at>start_at),
        plan TEXT NOT NULL CHECK(plan IN ('FREE','PLUS','PRO')),
        PRIMARY KEY(account_id,start_at))""",
        """CREATE TABLE IF NOT EXISTS character_attempts(
        id INTEGER PRIMARY KEY AUTOINCREMENT, account_id TEXT NOT NULL REFERENCES accounts(id),
        job_id TEXT NOT NULL, request_id TEXT NOT NULL, cycle_start INTEGER NOT NULL,
        characters INTEGER NOT NULL CHECK(characters>0),
        status TEXT NOT NULL CHECK(status IN ('reserved','consumed','released')),
        plan TEXT NOT NULL CHECK(plan IN ('FREE','PLUS','PRO')), created_at INTEGER NOT NULL,
        settled_at INTEGER, FOREIGN KEY(account_id,cycle_start) REFERENCES billing_cycles(account_id,start_at))""",
        """CREATE UNIQUE INDEX IF NOT EXISTS active_character_attempt ON character_attempts(job_id)
        WHERE status='reserved'""",
        """CREATE INDEX IF NOT EXISTS character_attempt_cycle ON character_attempts(account_id,cycle_start,status)""",
        """CREATE INDEX IF NOT EXISTS character_attempt_request ON character_attempts(account_id,request_id)""",
        """CREATE INDEX IF NOT EXISTS character_attempt_admission ON character_attempts(account_id,created_at)""",
        """CREATE TABLE IF NOT EXISTS narration_metadata(
        job_id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id),
        title TEXT NOT NULL, voice_id TEXT NOT NULL, characters INTEGER NOT NULL,
        completed_at INTEGER NOT NULL, expires_at INTEGER NOT NULL)""",
        """CREATE INDEX IF NOT EXISTS narration_metadata_owner ON narration_metadata(account_id,completed_at)""",
    ):
        db.execute(statement)

def month_at(anchor, offset):
    original=datetime.fromtimestamp(anchor,timezone.utc)
    index=original.year*12+original.month-1+offset
    year,month=divmod(index,12)
    month+=1
    return int(original.replace(year=year,month=month,day=min(original.day,calendar.monthrange(year,month)[1])).timestamp())

def free_period(anchor, now):
    anchor=min(anchor,now)
    first=datetime.fromtimestamp(anchor,timezone.utc)
    current=datetime.fromtimestamp(now,timezone.utc)
    offset=(current.year-first.year)*12+current.month-first.month
    start=month_at(anchor,offset)
    if start>now:
        offset-=1
        start=month_at(anchor,offset)
    return start,month_at(anchor,offset+1)

def period(db,owner,now=None):
    now=timestamp() if now is None else now
    row=db.execute("""SELECT s.*,a.suspended,a.verified_at FROM account_subscriptions s
        JOIN accounts a ON a.id=s.account_id WHERE s.account_id=?""",(owner,)).fetchone()
    if not row or row["suspended"] or row["verified_at"] is None:
        raise EntitlementError("Active verified account required")
    # Confirmed manual receipts are the authority for real paid access.
    active=db.execute("""SELECT plan,period_start,access_end FROM manual_payments
        WHERE account_id=? AND status='confirmed' AND period_start<=? AND access_end>?
        ORDER BY period_start DESC LIMIT 1""",(owner,now,now)).fetchone()
    if active:
        return active["plan"],active["period_start"],active["access_end"]
    prior=db.execute("""SELECT MAX(access_end) FROM manual_payments
        WHERE account_id=? AND period_start<=? AND access_end<=? AND access_end>period_start""",(owner,now,now)).fetchone()[0]
    if db.execute("SELECT 1 FROM manual_payments WHERE account_id=? LIMIT 1",(owner,)).fetchone():
        start,end=free_period(max(row["assigned_at"],prior or row["assigned_at"]),now)
        return "FREE",start,end
    # Phase 02 fixture compatibility only; v5 migration rejects legacy paid data.
    start,end=row["paid_start"],row["paid_end"]
    if row["plan"] in ("PLUS","PRO") and start is not None and end is not None and start<=now<end:
        return row["plan"],start,end
    # No unconfirmed paid period ever confers paid privileges. Expired paid periods
    # fall back to a fresh Free cycle anchored to expiry, not an old quota.
    anchor=max(row["assigned_at"],end) if end is not None and end<=now else row["assigned_at"]
    start,end=free_period(anchor,now)
    return "FREE",start,end

def effective_plan(db,owner,now=None):
    return period(db,owner,now)[0]

def summary(db,owner,now=None):
    plan,start,end=period(db,owner,now)
    sums={r[0]:r[1] for r in db.execute("""SELECT status,SUM(characters) FROM character_attempts
        WHERE account_id=? AND cycle_start=? GROUP BY status""",(owner,start))}
    used=sums.get("consumed",0)
    reserved=sums.get("reserved",0)
    from .rewards import bonus
    extra=bonus(db,owner,start,plan)
    limit=PLANS[plan]["quota"]
    if limit is not None: limit+=extra
    at=timestamp() if now is None else now
    next_paid=db.execute("""SELECT plan,period_start,period_end FROM manual_payments
        WHERE account_id=? AND status='confirmed' AND period_start>? AND access_end>period_start
        ORDER BY period_start LIMIT 1""",(owner,at)).fetchone()
    return {"plan":plan,"monthly_price_pkr":PLANS[plan]["price_pkr"],"character_quota":limit,"referral_bonus_characters":extra,
            "billing_method":"manual_whatsapp","auto_renewal":False,"scheduled_plan":dict(next_paid) if next_paid else None,
            "characters_used":used,"characters_reserved":reserved,
            "characters_remaining":None if limit is None else max(0,limit-used-reserved),
            "cycle_start":start,"cycle_end":end,"renewal_date":end if plan!="FREE" else None,
            "batch_generation":PLANS[plan]["batch"],"audio_retention_hours":PLANS[plan]["audio_hours"],
            "history_days":PLANS[plan]["history_days"]}

def check_voice(db,owner,voice_id,basic_voices):
    plan=effective_plan(db,owner)
    if plan=="FREE" and voice_id not in basic_voices:
        raise EntitlementError("This voice requires Plus or Pro")
    return plan

def reserve(db,owner,job_id,request_id,characters,voice_id,basic_voices,*,retry=False,now=None):
    now=timestamp() if now is None else now
    plan,start,end=period(db,owner,now)
    if plan=="FREE" and voice_id not in basic_voices:
        raise EntitlementError("This voice requires Plus or Pro")
    if not retry and db.execute("SELECT 1 FROM character_attempts WHERE account_id=? AND request_id=? LIMIT 1",(owner,request_id)).fetchone():
        raise EntitlementError("Request ID has already been used")
    db.execute("INSERT OR IGNORE INTO billing_cycles VALUES(?,?,?,?)",(owner,start,end,plan))
    # A cycle key can persist through a plan change at the same instant; the
    # active entitlement is authoritative, and consumed usage is never erased.
    db.execute("UPDATE billing_cycles SET end_at=?,plan=? WHERE account_id=? AND start_at=?",(end,plan,owner,start))
    from .rewards import bonus
    limit=PLANS[plan]["quota"]
    if limit is not None:
        limit+=bonus(db,owner,start,plan)
        used=db.execute("""SELECT COALESCE(SUM(characters),0) FROM character_attempts
            WHERE account_id=? AND cycle_start=? AND status IN ('reserved','consumed')""",(owner,start)).fetchone()[0]
        if used+characters>limit:
            raise QuotaExceeded("Monthly character allowance exceeded")
    else:
        recent=db.execute("SELECT COALESCE(SUM(characters),0) FROM character_attempts WHERE account_id=? AND created_at>?",
                          (owner,now-86400)).fetchone()[0]
        if recent+characters>PRO_24H_ADMISSION:
            raise QuotaExceeded("Temporary fair-use limit reached; try again later")
    db.execute("""INSERT INTO character_attempts(account_id,job_id,request_id,cycle_start,characters,status,plan,created_at)
        VALUES(?,?,?,?,?,'reserved',?,?)""",(owner,job_id,request_id,start,characters,plan,now))

def settle(db,job_id,consumed):
    db.execute("UPDATE character_attempts SET status=?,settled_at=? WHERE job_id=? AND status='reserved'",
               ("consumed" if consumed else "released",timestamp(),job_id))

def completed(db,job_id):
    row=db.execute("""SELECT a.*,j.title,j.voice_id FROM character_attempts a JOIN jobs j ON j.id=a.job_id
        WHERE a.job_id=? AND a.status='reserved'""",(job_id,)).fetchone()
    if not row:
        return 5*3600
    plan=row["plan"]
    rules=PLANS[plan]
    now=timestamp()
    settle(db,job_id,True)
    if rules["history_days"]:
        db.execute("""INSERT OR REPLACE INTO narration_metadata VALUES(?,?,?,?,?,?,?)""",
                   (job_id,row["account_id"],row["title"],row["voice_id"],row["characters"],now,now+rules["history_days"]*86400))
    return rules["audio_hours"]*3600

def history(db,owner,page,size):
    # Paid metadata is private, bounded in time, and separate from playable audio.
    plan=effective_plan(db,owner)
    if not PLANS[plan]["history_days"]:
        return {"items":[],"page":page,"has_more":False}
    now=timestamp()
    cutoff=now-PLANS[plan]["history_days"]*86400
    rows=db.execute("""SELECT m.job_id,m.title,m.voice_id,m.characters,m.completed_at,m.expires_at,
        CASE WHEN j.id IS NOT NULL AND j.deleted=0 AND j.status='completed' AND j.expires_at>? THEN 1 ELSE 0 END AS audio_available
        FROM narration_metadata m LEFT JOIN jobs j ON j.id=m.job_id
        WHERE m.account_id=? AND m.expires_at>? AND m.completed_at>=?
        ORDER BY m.completed_at DESC,m.job_id DESC LIMIT ? OFFSET ?""",(now,owner,now,cutoff,size+1,(page-1)*size)).fetchall()
    return {"items":[dict(r) for r in rows[:size]],"page":page,"has_more":len(rows)>size}

def usage_history(db,owner,page,size):
    rows=db.execute("""SELECT job_id,cycle_start,characters,status,plan,created_at,settled_at
        FROM character_attempts WHERE account_id=? ORDER BY id DESC LIMIT ? OFFSET ?""",
                    (owner,size+1,(page-1)*size)).fetchall()
    return {"items":[dict(r) for r in rows[:size]],"page":page,"has_more":len(rows)>size}
