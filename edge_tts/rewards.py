"""Referral attribution, affiliate approval and append-only wallet accounting."""
from __future__ import annotations
import re
import secrets
import uuid
from urllib.parse import urlsplit
from .accounts import audit
from . import subscriptions as billing

BONUS=2000
MIN_WITHDRAWAL=50000  # paisa
HOLD_SECONDS=7*86400
RATES={"PLUS":10000,"PRO":30000}
METHODS=("bank","jazzcash","easypaisa")

class RewardError(Exception): pass
class RewardConflict(Exception): pass

def migrate(db):
    for sql in (
        """CREATE TABLE IF NOT EXISTS affiliates(
        account_id TEXT PRIMARY KEY REFERENCES accounts(id), code TEXT NOT NULL UNIQUE,
        channel TEXT NOT NULL, profile_url TEXT NOT NULL, contact TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('pending','approved','rejected','suspended')),
        created_at INTEGER NOT NULL, reviewed_at INTEGER, reviewed_by TEXT REFERENCES accounts(id))""",
        """CREATE TABLE IF NOT EXISTS referral_blocks(
        account_id TEXT PRIMARY KEY REFERENCES accounts(id), actor_id TEXT NOT NULL REFERENCES accounts(id),
        created_at INTEGER NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS reward_attributions(
        customer_id TEXT PRIMARY KEY REFERENCES accounts(id), partner_id TEXT NOT NULL REFERENCES accounts(id),
        kind TEXT NOT NULL CHECK(kind IN ('referral','affiliate')), created_at INTEGER NOT NULL,
        verified_at INTEGER, CHECK(customer_id<>partner_id))""",
        """CREATE INDEX IF NOT EXISTS reward_partner ON reward_attributions(partner_id,kind)""",
        """CREATE TABLE IF NOT EXISTS referral_bonuses(
        account_id TEXT PRIMARY KEY REFERENCES accounts(id), cycle_start INTEGER NOT NULL,
        characters INTEGER NOT NULL CHECK(characters=2000), created_at INTEGER NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS affiliate_click_days(
        account_id TEXT NOT NULL REFERENCES affiliates(account_id), day INTEGER NOT NULL,
        clicks INTEGER NOT NULL CHECK(clicks>=0), PRIMARY KEY(account_id,day))""",
        """CREATE TABLE IF NOT EXISTS reward_commissions(
        payment_id TEXT PRIMARY KEY REFERENCES manual_payments(id),
        partner_id TEXT NOT NULL REFERENCES accounts(id), customer_id TEXT NOT NULL REFERENCES accounts(id),
        kind TEXT NOT NULL CHECK(kind IN ('referral','affiliate')), amount_minor INTEGER NOT NULL CHECK(amount_minor IN (10000,30000)),
        status TEXT NOT NULL CHECK(status IN ('pending','approved','reversed','rejected')),
        created_at INTEGER NOT NULL, eligible_at INTEGER NOT NULL, reviewed_at INTEGER,
        reviewed_by TEXT REFERENCES accounts(id), CHECK(partner_id<>customer_id))""",
        """CREATE INDEX IF NOT EXISTS reward_commission_owner ON reward_commissions(partner_id,status)""",
        """CREATE TABLE IF NOT EXISTS reward_withdrawals(
        id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id),
        request_id TEXT NOT NULL, amount_minor INTEGER NOT NULL CHECK(amount_minor>=50000),
        method TEXT NOT NULL CHECK(method IN ('bank','jazzcash','easypaisa')),
        status TEXT NOT NULL CHECK(status IN ('pending','approved','rejected','paid')),
        created_at INTEGER NOT NULL, reviewed_at INTEGER, reviewed_by TEXT REFERENCES accounts(id),
        paid_at INTEGER, paid_by TEXT REFERENCES accounts(id), payout_reference TEXT,
        UNIQUE(account_id,request_id), UNIQUE(method,payout_reference))""",
        """CREATE INDEX IF NOT EXISTS reward_withdrawal_owner ON reward_withdrawals(account_id,status)""",
        """CREATE TABLE IF NOT EXISTS wallet_ledger(
        id INTEGER PRIMARY KEY AUTOINCREMENT, account_id TEXT NOT NULL REFERENCES accounts(id),
        kind TEXT NOT NULL CHECK(kind IN ('commission_credit','commission_reversal','withdrawal_reserve','withdrawal_release')),
        source_id TEXT NOT NULL, amount_minor INTEGER NOT NULL CHECK(amount_minor<>0),
        created_at INTEGER NOT NULL, UNIQUE(kind,source_id))""",
        """CREATE INDEX IF NOT EXISTS wallet_ledger_owner ON wallet_ledger(account_id,id)""",
        """CREATE TABLE IF NOT EXISTS reward_audit(
        id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id TEXT REFERENCES accounts(id),
        event TEXT NOT NULL, subject TEXT NOT NULL, created_at INTEGER NOT NULL)""",
    ):
        db.execute(sql)

def now():
    return billing.timestamp()

def log(db,actor,event,subject):
    db.execute("INSERT INTO reward_audit(actor_id,event,subject,created_at) VALUES(?,?,?,?)",(actor,event,subject,now()))
    audit(db,actor,event+":"+subject)

def active_user(db,owner):
    row=db.execute("SELECT id,role,suspended,verified_at FROM accounts WHERE id=?",(owner,)).fetchone()
    if not row or row["suspended"] or row["verified_at"] is None:
        raise RewardError("Verified active account required")
    return row

def admin(db,actor):
    if active_user(db,actor)["role"]!="admin":
        raise RewardError("Administrator required")

def eligible(db,partner,kind):
    row=db.execute("SELECT verified_at,suspended FROM accounts WHERE id=?",(partner,)).fetchone()
    if not row or row["verified_at"] is None or row["suspended"]:
        return False
    if kind=="referral":
        return not db.execute("SELECT 1 FROM referral_blocks WHERE account_id=?",(partner,)).fetchone()
    return bool(db.execute("SELECT 1 FROM affiliates WHERE account_id=? AND status='approved'",(partner,)).fetchone())

def find_partner(db,kind,code):
    code=code.strip().upper()
    if kind=="referral":
        row=db.execute("SELECT id FROM accounts WHERE referral_code=?",(code,)).fetchone()
    elif kind=="affiliate":
        row=db.execute("SELECT account_id FROM affiliates WHERE code=?",(code,)).fetchone()
    else:
        return None
    return row[0] if row and eligible(db,row[0],kind) else None

def attribute(db,customer,kind,code):
    # Called only within creation of a new account; no post-registration overwrite.
    if not kind or not code: return
    partner=find_partner(db,kind,code)
    if partner and customer!=partner:
        db.execute("INSERT OR IGNORE INTO reward_attributions(customer_id,partner_id,kind,created_at) VALUES(?,?,?,?)",
                   (customer,partner,kind,now()))

def verified(db,customer):
    row=db.execute("SELECT * FROM reward_attributions WHERE customer_id=? AND verified_at IS NULL",(customer,)).fetchone()
    if not row or not eligible(db,row["partner_id"],row["kind"]): return
    db.execute("UPDATE reward_attributions SET verified_at=? WHERE customer_id=?",(now(),customer))
    if row["kind"]=="referral":
        plan,start,end=billing.period(db,customer)
        if plan=="FREE":
            db.execute("INSERT OR IGNORE INTO referral_bonuses VALUES(?,?,?,?)",(customer,start,BONUS,now()))
    log(db,customer,"reward_attribution_verified",customer)

def bonus(db,owner,cycle_start,plan):
    if plan!="FREE": return 0
    row=db.execute("SELECT characters FROM referral_bonuses WHERE account_id=? AND cycle_start=?",(owner,cycle_start)).fetchone()
    return row[0] if row else 0

def affiliate_click(store,code):
    with store.tx() as db:
        owner=find_partner(db,"affiliate",code)
        if not owner: return False
        day=now()//86400
        # Raw traffic count, not unique humans. Retain daily aggregates only.
        db.execute("DELETE FROM affiliate_click_days WHERE day<?",(day-365,))
        db.execute("""INSERT INTO affiliate_click_days VALUES(?,?,1)
            ON CONFLICT(account_id,day) DO UPDATE SET clicks=MIN(clicks+1,1000000)""",(owner,day))
        return True

def apply(store,owner,channel,profile_url,contact):
    channel=" ".join(channel.split()); contact=" ".join(contact.split()); profile_url=profile_url.strip()
    try: url=urlsplit(profile_url)
    except ValueError: raise RewardError("Enter a valid HTTPS profile URL")
    if not 1<=len(channel)<=100 or not 1<=len(contact)<=200 or len(profile_url)>500 or url.scheme!="https" or not url.hostname or url.username or url.password:
        raise RewardError("Enter channel, contact and a valid HTTPS profile URL")
    with store.tx() as db:
        active_user(db,owner)
        old=db.execute("SELECT * FROM affiliates WHERE account_id=?",(owner,)).fetchone()
        if old and old["status"]!="rejected":
            raise RewardConflict("Affiliate application already exists")
        if old:
            db.execute("""UPDATE affiliates SET channel=?,profile_url=?,contact=?,status='pending',reviewed_at=NULL,reviewed_by=NULL
                       WHERE account_id=?""",(channel,profile_url,contact,owner))
        else:
            db.execute("INSERT INTO affiliates(account_id,code,channel,profile_url,contact,status,created_at) VALUES(?,?,?,?,?,'pending',?)",
                       (owner,"AFF"+secrets.token_hex(12).upper(),channel,profile_url,contact,now()))
        log(db,owner,"affiliate_applied",owner)

def affiliate_review(store,actor,owner,status):
    with store.tx() as db:
        admin(db,actor)
        if owner==actor: raise RewardError("Cannot review your own account")
        row=db.execute("SELECT status FROM affiliates WHERE account_id=?",(owner,)).fetchone()
        if not row: raise RewardError("Application not found")
        transitions={"pending":{"approved","rejected"},"approved":{"suspended"},"suspended":{"approved"}}
        if status==row["status"]: return
        if status not in transitions.get(row["status"],set()):
            raise RewardConflict("Invalid affiliate status transition")
        if status=="approved": active_user(db,owner)
        db.execute("UPDATE affiliates SET status=?,reviewed_at=?,reviewed_by=? WHERE account_id=?",(status,now(),actor,owner))
        log(db,actor,"affiliate_"+status,owner)

def block_referral(store,actor,owner,blocked):
    with store.tx() as db:
        admin(db,actor)
        if actor==owner: raise RewardError("Cannot review your own account")
        if not db.execute("SELECT 1 FROM accounts WHERE id=?",(owner,)).fetchone(): raise RewardError("Account not found")
        if blocked:
            db.execute("INSERT OR IGNORE INTO referral_blocks VALUES(?,?,?)",(owner,actor,now()))
        else: db.execute("DELETE FROM referral_blocks WHERE account_id=?",(owner,))
        log(db,actor,"referral_blocked" if blocked else "referral_unblocked",owner)

def payment_confirmed(db,payment_id):
    p=db.execute("SELECT * FROM manual_payments WHERE id=? AND status='confirmed'",(payment_id,)).fetchone()
    if not p: return
    a=db.execute("SELECT * FROM reward_attributions WHERE customer_id=? AND verified_at IS NOT NULL",(p["account_id"],)).fetchone()
    if not a or not eligible(db,a["partner_id"],a["kind"]): return
    db.execute("""INSERT OR IGNORE INTO reward_commissions(payment_id,partner_id,customer_id,kind,amount_minor,status,created_at,eligible_at)
        VALUES(?,?,?,?,?,'pending',?,?)""",(payment_id,a["partner_id"],p["account_id"],a["kind"],RATES[p["plan"]],p["confirmed_at"],p["confirmed_at"]+HOLD_SECONDS))
    log(db,p["confirmed_by"],"commission_pending",payment_id)

def ledger(db,owner,kind,source,amount):
    db.execute("INSERT INTO wallet_ledger(account_id,kind,source_id,amount_minor,created_at) VALUES(?,?,?,?,?)",
               (owner,kind,source,amount,now()))

def balance(db,owner):
    return db.execute("SELECT COALESCE(SUM(amount_minor),0) FROM wallet_ledger WHERE account_id=?",(owner,)).fetchone()[0]

def payment_reversed(db,payment_id,actor):
    c=db.execute("SELECT * FROM reward_commissions WHERE payment_id=?",(payment_id,)).fetchone()
    if not c or c["status"]=="reversed": return
    if c["status"]=="approved":
        ledger(db,c["partner_id"],"commission_reversal",payment_id,-c["amount_minor"])
    db.execute("UPDATE reward_commissions SET status='reversed',reviewed_at=?,reviewed_by=? WHERE payment_id=?",(now(),actor,payment_id))
    log(db,actor,"commission_reversed",payment_id)

def review_commission(store,actor,payment_id,decision):
    with store.tx() as db:
        admin(db,actor)
        c=db.execute("SELECT * FROM reward_commissions WHERE payment_id=?",(payment_id,)).fetchone()
        if not c: raise RewardError("Commission not found")
        if actor==c["partner_id"]: raise RewardError("Cannot review your own commission")
        if decision==c["status"]: return
        if c["status"]!="pending" or decision not in ("approved","rejected"):
            raise RewardConflict("Commission already reviewed")
        if decision=="approved":
            if now()<c["eligible_at"]: raise RewardConflict("Commission is still in its holding period")
            if not eligible(db,c["partner_id"],c["kind"]): raise RewardConflict("Partner is not eligible")
            if not db.execute("SELECT 1 FROM manual_payments WHERE id=? AND status='confirmed'",(payment_id,)).fetchone():
                raise RewardConflict("Payment no longer confirmed")
            ledger(db,c["partner_id"],"commission_credit",payment_id,c["amount_minor"])
        db.execute("UPDATE reward_commissions SET status=?,reviewed_at=?,reviewed_by=? WHERE payment_id=?",(decision,now(),actor,payment_id))
        log(db,actor,"commission_"+decision,payment_id)

def request_withdrawal(store,owner,amount_minor,method,request_id):
    if type(amount_minor) is not int or not MIN_WITHDRAWAL<=amount_minor<=100000000 or method not in METHODS:
        raise RewardError("Minimum withdrawal is Rs. 500; select a supported payout method")
    with store.tx() as db:
        active_user(db,owner)
        old=db.execute("SELECT * FROM reward_withdrawals WHERE account_id=? AND request_id=?",(owner,request_id)).fetchone()
        if old:
            if (old["amount_minor"],old["method"])!=(amount_minor,method): raise RewardConflict("Withdrawal request ID already used")
            return dict(old)
        if balance(db,owner)<amount_minor: raise RewardConflict("Insufficient available wallet balance")
        wid=uuid.uuid4().hex
        db.execute("""INSERT INTO reward_withdrawals(id,account_id,request_id,amount_minor,method,status,created_at)
                      VALUES(?,?,?,?,?,'pending',?)""",(wid,owner,request_id,amount_minor,method,now()))
        ledger(db,owner,"withdrawal_reserve",wid,-amount_minor)
        log(db,owner,"withdrawal_requested",wid)
        return dict(db.execute("SELECT * FROM reward_withdrawals WHERE id=?",(wid,)).fetchone())

def review_withdrawal(store,actor,wid,decision,reference=""):
    with store.tx() as db:
        admin(db,actor)
        w=db.execute("SELECT * FROM reward_withdrawals WHERE id=?",(wid,)).fetchone()
        if not w: raise RewardError("Withdrawal not found")
        if actor==w["account_id"]: raise RewardError("Cannot review your own withdrawal")
        reference=reference.strip().upper()
        if decision==w["status"]:
            if decision=="paid" and reference!=w["payout_reference"]: raise RewardConflict("Payout reference mismatch")
            return dict(w)
        if decision=="rejected" and w["status"] in ("pending","approved"):
            ledger(db,w["account_id"],"withdrawal_release",wid,w["amount_minor"])
            db.execute("UPDATE reward_withdrawals SET status='rejected',reviewed_at=?,reviewed_by=? WHERE id=?",(now(),actor,wid))
        elif decision=="approved" and w["status"]=="pending":
            active_user(db,w["account_id"])
            if balance(db,w["account_id"])<0: raise RewardConflict("Wallet deficit; resolve reversed commissions first")
            db.execute("UPDATE reward_withdrawals SET status='approved',reviewed_at=?,reviewed_by=? WHERE id=?",(now(),actor,wid))
        elif decision=="paid" and w["status"]=="approved":
            # Record an actual external payout, even if a later reversal made
            # the wallet negative. UI warns admin to recheck before sending.
            if not re.fullmatch(r"[A-Z0-9][A-Z0-9 ._:/-]{2,119}",reference):
                raise RewardError("Actual payout transaction reference required")
            if db.execute("SELECT 1 FROM reward_withdrawals WHERE method=? AND payout_reference=?",(w["method"],reference)).fetchone():
                raise RewardConflict("Payout transaction reference already used")
            db.execute("UPDATE reward_withdrawals SET status='paid',paid_at=?,paid_by=?,payout_reference=? WHERE id=?",(now(),actor,reference,wid))
        else:
            raise RewardConflict("Invalid withdrawal status transition")
        log(db,actor,"withdrawal_"+decision,wid)
        return dict(db.execute("SELECT * FROM reward_withdrawals WHERE id=?",(wid,)).fetchone())

def dashboard(store,owner):
    with store.tx() as db:
        active_user(db,owner)
        a=db.execute("SELECT referral_code FROM accounts WHERE id=?",(owner,)).fetchone()
        af=db.execute("SELECT * FROM affiliates WHERE account_id=?",(owner,)).fetchone()
        counts={}
        for kind in ("referral","affiliate"):
            registrations=db.execute("SELECT COUNT(*) FROM reward_attributions WHERE partner_id=? AND kind=? AND verified_at IS NOT NULL",(owner,kind)).fetchone()[0]
            conversions=db.execute("""SELECT COUNT(DISTINCT a.customer_id) FROM reward_attributions a JOIN manual_payments p
                ON p.account_id=a.customer_id AND p.status='confirmed' WHERE a.partner_id=? AND a.kind=? AND a.verified_at IS NOT NULL""",(owner,kind)).fetchone()[0]
            sums={r[0]:r[1] for r in db.execute("SELECT status,SUM(amount_minor) FROM reward_commissions WHERE partner_id=? AND kind=? GROUP BY status",(owner,kind))}
            counts[kind]={"registrations":registrations,"paid_conversions":conversions,"pending_minor":sums.get("pending",0),
                          "approved_minor":sums.get("approved",0),"reversed_minor":sums.get("reversed",0)}
        total=balance(db,owner)
        pending=sum(x["pending_minor"] for x in counts.values())
        wd={r[0]:r[1] for r in db.execute("SELECT status,SUM(amount_minor) FROM reward_withdrawals WHERE account_id=? GROUP BY status",(owner,))}
        clicks=db.execute("SELECT COALESCE(SUM(clicks),0) FROM affiliate_click_days WHERE account_id=?",(owner,)).fetchone()[0]
        return {"referral_code":a[0],"referral_enabled":eligible(db,owner,"referral"),
                "referral":counts["referral"],"affiliate":{**counts["affiliate"],"status":af["status"] if af else None,"code":af["code"] if af and eligible(db,owner,"affiliate") else None,"clicks":clicks},"wallet":{"available_minor":max(total,0),"deficit_minor":max(-total,0),"pending_minor":pending,
                "reserved_minor":wd.get("pending",0)+wd.get("approved",0),"paid_minor":wd.get("paid",0),"minimum_minor":MIN_WITHDRAWAL},
                "withdrawals":[{k:r[k] for k in ("id","amount_minor","method","status","created_at","paid_at")} for r in db.execute("SELECT * FROM reward_withdrawals WHERE account_id=? ORDER BY created_at DESC,id DESC LIMIT 100",(owner,))]}

def admin_list(store,actor,kind,page,size):
    queries={
        "affiliates":"SELECT f.*,a.email FROM affiliates f JOIN accounts a ON a.id=f.account_id ORDER BY f.created_at DESC,f.account_id",
        "commissions":"SELECT c.*,a.email AS partner_email FROM reward_commissions c JOIN accounts a ON a.id=c.partner_id ORDER BY c.created_at DESC,c.payment_id",
        "withdrawals":"""SELECT w.*,a.email,COALESCE((SELECT SUM(l.amount_minor) FROM wallet_ledger l WHERE l.account_id=w.account_id),0) AS wallet_balance_minor
                     FROM reward_withdrawals w JOIN accounts a ON a.id=w.account_id ORDER BY w.created_at DESC,w.id""",
        "referrals":"""SELECT r.*,a.email AS partner_email,CASE WHEN b.account_id IS NULL THEN 0 ELSE 1 END AS blocked
                     FROM reward_attributions r JOIN accounts a ON a.id=r.partner_id LEFT JOIN referral_blocks b ON b.account_id=r.partner_id
                     ORDER BY r.created_at DESC,r.customer_id""",
        "audit":"SELECT * FROM reward_audit ORDER BY id DESC",
    }
    if kind not in queries: raise RewardError("Invalid report")
    with store.tx() as db:
        admin(db,actor)
        rows=db.execute(queries[kind]+" LIMIT ? OFFSET ?",(size+1,(page-1)*size)).fetchall()
        return {"items":[dict(r) for r in rows[:size]],"page":page,"has_more":len(rows)>size}
