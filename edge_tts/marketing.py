"""Administrative reporting and privacy-minimal marketing attribution."""
import csv
import io
import re
from datetime import datetime, timezone
from . import subscriptions as billing
from .accounts import audit
from .rewards import admin, RewardError

SLUG=re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
DESTINATIONS={"/pricing","/account?mode=register","/refer","/affiliate","https://wa.me/923442277804"}

def migrate(db):
    for sql in (
        """CREATE TABLE IF NOT EXISTS marketing_campaigns(
        slug TEXT PRIMARY KEY, source TEXT NOT NULL, title TEXT NOT NULL,
        enabled INTEGER NOT NULL CHECK(enabled IN(0,1)), created_at INTEGER NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS marketing_visits(
        slug TEXT NOT NULL REFERENCES marketing_campaigns(slug), day INTEGER NOT NULL,
        visits INTEGER NOT NULL, PRIMARY KEY(slug,day))""",
        """CREATE TABLE IF NOT EXISTS marketing_attribution(
        account_id TEXT PRIMARY KEY REFERENCES accounts(id), slug TEXT NOT NULL REFERENCES marketing_campaigns(slug),
        created_at INTEGER NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS marketing_banners(
        id INTEGER PRIMARY KEY CHECK(id=1), text TEXT NOT NULL, destination TEXT NOT NULL,
        enabled INTEGER NOT NULL CHECK(enabled IN(0,1)), starts_at INTEGER NOT NULL, ends_at INTEGER NOT NULL)""",
    ): db.execute(sql)

def campaign_match(db,source,slug):
    if not source or not slug or not SLUG.fullmatch(slug) or not SLUG.fullmatch(source): return None
    return db.execute("SELECT slug FROM marketing_campaigns WHERE slug=? AND source=? AND enabled=1",(slug,source)).fetchone()

def attribute(db,owner,source,slug):
    if campaign_match(db,source,slug):
        db.execute("INSERT OR IGNORE INTO marketing_attribution VALUES(?,?,?)",(owner,slug,billing.timestamp()))

def visit(store,source,slug):
    with store.tx() as db:
        if campaign_match(db,source,slug):
            day=billing.timestamp()//86400
            db.execute("""INSERT INTO marketing_visits VALUES(?,?,1) ON CONFLICT(slug,day)
                DO UPDATE SET visits=MIN(visits+1,1000000)""",(slug,day))
            db.execute("DELETE FROM marketing_visits WHERE day<?",(day-365,))

def public_banner(store):
    with store.tx() as db:
        t=billing.timestamp()
        row=db.execute("SELECT text,destination FROM marketing_banners WHERE id=1 AND enabled=1 AND starts_at<=? AND ends_at>?",(t,t)).fetchone()
        return dict(row) if row else None

def save_campaign(store,actor,slug,source,title,enabled):
    slug=slug.strip().lower();source=source.strip().lower();title=" ".join(title.split())
    if not SLUG.fullmatch(slug) or not SLUG.fullmatch(source) or not 1<=len(title)<=120: raise RewardError("Invalid campaign slug, source or title")
    with store.tx() as db:
        admin(db,actor)
        old=db.execute("SELECT source FROM marketing_campaigns WHERE slug=?",(slug,)).fetchone()
        if old and old[0]!=source: raise RewardError("Existing campaign source cannot change; use a new slug")
        db.execute("""INSERT INTO marketing_campaigns VALUES(?,?,?,?,?) ON CONFLICT(slug)
            DO UPDATE SET title=excluded.title,enabled=excluded.enabled""",(slug,source,title,int(enabled),billing.timestamp()))
        audit(db,actor,"campaign_saved:"+slug)

def save_banner(store,actor,text,destination,enabled,starts_at,ends_at):
    text=" ".join(text.split())
    if not 1<=len(text)<=240 or destination not in DESTINATIONS or ends_at<=starts_at:
        raise RewardError("Invalid banner text, destination or date range")
    with store.tx() as db:
        admin(db,actor)
        db.execute("""INSERT INTO marketing_banners VALUES(1,?,?,?,?,?) ON CONFLICT(id)
            DO UPDATE SET text=excluded.text,destination=excluded.destination,enabled=excluded.enabled,
            starts_at=excluded.starts_at,ends_at=excluded.ends_at""",(text,destination,int(enabled),starts_at,ends_at))
        audit(db,actor,"marketing_banner_saved")

def campaigns(store,actor,page,size):
    with store.tx() as db:
        admin(db,actor)
        rows=db.execute("""SELECT c.*,
            COALESCE((SELECT SUM(visits) FROM marketing_visits v WHERE v.slug=c.slug),0) AS visits,
            (SELECT COUNT(*) FROM marketing_attribution m JOIN accounts a ON a.id=m.account_id WHERE m.slug=c.slug AND a.verified_at IS NOT NULL) AS registrations,
            (SELECT COUNT(DISTINCT p.account_id) FROM manual_payments p JOIN marketing_attribution m ON m.account_id=p.account_id WHERE m.slug=c.slug AND p.status='confirmed') AS paid_customers,
            COALESCE((SELECT SUM(p.amount_pkr) FROM manual_payments p JOIN marketing_attribution m ON m.account_id=p.account_id WHERE m.slug=c.slug AND p.status='confirmed'),0) AS revenue_pkr,
            COALESCE((SELECT SUM(r.amount_minor) FROM reward_commissions r JOIN marketing_attribution m ON m.account_id=r.customer_id WHERE m.slug=c.slug AND r.status IN ('pending','approved')),0) AS commission_minor
            FROM marketing_campaigns c ORDER BY c.created_at DESC,c.slug LIMIT ? OFFSET ?""",(size+1,(page-1)*size)).fetchall()
        banner=db.execute("SELECT * FROM marketing_banners WHERE id=1").fetchone()
        return {"items":[dict(r) for r in rows[:size]],"page":page,"has_more":len(rows)>size,"banner":dict(banner) if banner else None}

def users(store,actor,page,size,query=""):
    with store.tx() as db:
        admin(db,actor)
        t=billing.timestamp()
        rows=db.execute("""SELECT id,email,name,role,verified_at,suspended,created_at FROM accounts
            WHERE instr(lower(email),lower(?))>0 OR instr(lower(name),lower(?))>0
            ORDER BY created_at DESC,id LIMIT ? OFFSET ?""",(query,query,size+1,(page-1)*size)).fetchall()
        result=[]
        for row in rows[:size]:
            item=dict(row)
            if row["verified_at"] is not None and not row["suspended"]:
                sub=billing.summary(db,row["id"],t)
                item.update({k:sub[k] for k in ("plan","characters_used","characters_reserved","characters_remaining","cycle_end")})
            result.append(item)
        return {"items":result,"page":page,"has_more":len(rows)>size}

def suspend(store,actor,owner,suspended):
    with store.tx() as db:
        admin(db,actor)
        row=db.execute("SELECT role FROM accounts WHERE id=?",(owner,)).fetchone()
        if not row or row["role"]=="admin" or owner==actor: raise RewardError("Only non-admin customer accounts may be suspended")
        db.execute("UPDATE accounts SET suspended=? WHERE id=?",(int(suspended),owner))
        if suspended:
            db.execute("DELETE FROM account_sessions WHERE account_id=?",(owner,))
            db.execute("UPDATE jobs SET share_token=NULL WHERE owner_id=?",(owner,))
            queued=[r[0] for r in db.execute("SELECT id FROM jobs WHERE owner_id=? AND deleted=0 AND status='queued'",(owner,))]
            for jid in queued:
                db.execute("UPDATE jobs SET status='failed',error='Account unavailable',updated_at=? WHERE id=?",(datetime.now(timezone.utc).isoformat(),jid))
                billing.settle(db,jid,False)
            db.execute("DELETE FROM owner_turns WHERE owner_id=?",(owner,))
        audit(db,actor,("account_suspended:" if suspended else "account_restored:")+owner)

def overview(store,actor):
    t=billing.timestamp()
    month=int(datetime.fromtimestamp(t,timezone.utc).replace(day=1,hour=0,minute=0,second=0,microsecond=0).timestamp())
    with store.tx() as db:
        admin(db,actor)
        def scalar(sql,args=()): return db.execute(sql,args).fetchone()[0]
        plans={p:0 for p in billing.PLANS}
        # Production paid access comes from confirmed active receipt periods.
        for r in db.execute("""SELECT COALESCE((SELECT p.plan FROM manual_payments p WHERE p.account_id=a.id
            AND p.status='confirmed' AND p.period_start<=? AND p.access_end>? ORDER BY p.period_start DESC LIMIT 1),'FREE') AS plan,COUNT(*) AS n
            FROM accounts a WHERE verified_at IS NOT NULL AND suspended=0 GROUP BY plan""",(t,t)):
            plans[r["plan"]]=r["n"]
        return {"registered":scalar("SELECT COUNT(*) FROM accounts"),
            "verified":scalar("SELECT COUNT(*) FROM accounts WHERE verified_at IS NOT NULL"),
            "suspended":scalar("SELECT COUNT(*) FROM accounts WHERE suspended=1"),"plans":plans,
            "monthly_gross_pkr":scalar("SELECT COALESCE(SUM(amount_pkr),0) FROM manual_payments WHERE confirmed_at>=?",(month,)),
            "monthly_reversed_pkr":scalar("SELECT COALESCE(SUM(amount_pkr),0) FROM manual_payments WHERE reversed_at>=?",(month,)),
            "pending_commission_minor":scalar("SELECT COALESCE(SUM(amount_minor),0) FROM reward_commissions WHERE status='pending'"),
            "pending_withdrawals":scalar("SELECT COUNT(*) FROM reward_withdrawals WHERE status IN ('pending','approved')"),
            "expiring_7d":scalar("SELECT COUNT(DISTINCT account_id) FROM manual_payments WHERE status='confirmed' AND access_end>? AND access_end<=?",(t,t+7*86400)),
            "jobs":{r[0]:r[1] for r in db.execute("SELECT status,COUNT(*) FROM jobs WHERE deleted=0 GROUP BY status")},
            "database":"ready","billing":"manual_whatsapp"}

def audit_page(store,actor,page,size):
    with store.tx() as db:
        admin(db,actor)
        rows=db.execute("SELECT id,account_id,event,created_at FROM account_audit ORDER BY id DESC LIMIT ? OFFSET ?",(size+1,(page-1)*size)).fetchall()
        return {"items":[dict(r) for r in rows[:size]],"page":page,"has_more":len(rows)>size}

EXPORTS={
    "payments":"SELECT id,account_id,plan,amount_pkr,method,reference,status,confirmed_at,period_start,period_end FROM manual_payments ORDER BY confirmed_at DESC,id",
    "commissions":"SELECT payment_id,partner_id,customer_id,kind,amount_minor,status,created_at FROM reward_commissions ORDER BY created_at DESC,payment_id",
    "withdrawals":"SELECT id,account_id,amount_minor,method,status,created_at,paid_at,payout_reference FROM reward_withdrawals ORDER BY created_at DESC,id",
    "users":"SELECT id,email,name,role,verified_at,suspended,created_at FROM accounts ORDER BY created_at DESC,id",
}
def csv_report(store,actor,kind):
    if kind not in EXPORTS: raise RewardError("Invalid export")
    with store.tx() as db:
        admin(db,actor)
        cursor=db.execute(EXPORTS[kind]+" LIMIT 10001")
        rows=cursor.fetchall()
        if len(rows)>10000: raise RewardError("Export exceeds 10,000 records; use paginated reports")
        out=io.StringIO();writer=csv.writer(out)
        writer.writerow([d[0] for d in cursor.description])
        def safe(v):
            if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")): return "'"+v
            if isinstance(v,str) and v.startswith(("\t","\r","\n")): return "'"+v
            return v
        writer.writerows([safe(v) for v in row] for row in rows)
        audit(db,actor,"admin_export:"+kind)
        return out.getvalue()
