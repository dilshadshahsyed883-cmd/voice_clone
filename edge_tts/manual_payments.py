"""Manual payment receipts and entitlement periods. No external checkout."""
import re
import uuid
from . import subscriptions as billing
from .accounts import audit, normalize_email

WHATSAPP_NUMBER="923442277804"
WHATSAPP_URL="https://wa.me/"+WHATSAPP_NUMBER
METHODS=("bank","jazzcash","easypaisa","other")
RANK={"FREE":0,"PLUS":1,"PRO":2}

class PaymentError(Exception): pass
class PaymentConflict(Exception): pass

def migrate(db):
    for sql in (
        """CREATE TABLE IF NOT EXISTS manual_payments(
            id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id),
            plan TEXT NOT NULL CHECK(plan IN ('PLUS','PRO')),
            amount_pkr INTEGER NOT NULL CHECK(amount_pkr IN (500,1500)),
            method TEXT NOT NULL CHECK(method IN ('bank','jazzcash','easypaisa','other')),
            reference TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('confirmed','refunded','chargeback')),
            confirmed_by TEXT NOT NULL REFERENCES accounts(id), confirmed_at INTEGER NOT NULL,
            period_start INTEGER NOT NULL, period_end INTEGER NOT NULL CHECK(period_end>period_start),
            access_end INTEGER NOT NULL CHECK(access_end>=period_start AND access_end<=period_end),
            reversed_at INTEGER, reversed_by TEXT REFERENCES accounts(id), reversal_reference TEXT,
            UNIQUE(method,reference),
            CHECK((plan='PLUS' AND amount_pkr=500) OR (plan='PRO' AND amount_pkr=1500)))""",
        """CREATE UNIQUE INDEX IF NOT EXISTS manual_reversal_reference ON manual_payments(method,reversal_reference) WHERE reversal_reference IS NOT NULL""",
        """CREATE INDEX IF NOT EXISTS manual_payment_owner ON manual_payments(account_id,period_start,access_end)""",
        """CREATE TABLE IF NOT EXISTS manual_payment_events(
            id INTEGER PRIMARY KEY AUTOINCREMENT, payment_id TEXT NOT NULL REFERENCES manual_payments(id),
            actor_id TEXT NOT NULL REFERENCES accounts(id), event TEXT NOT NULL,
            created_at INTEGER NOT NULL, detail TEXT NOT NULL DEFAULT '')""",
    ):
        db.execute(sql)

def admin(db,actor):
    row=db.execute("SELECT role,verified_at,suspended FROM accounts WHERE id=?",(actor,)).fetchone()
    if not row or row["role"]!="admin" or row["verified_at"] is None or row["suspended"]:
        raise PaymentError("Administrator authorization required")

def clean_ref(value):
    value=value.strip().upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9 ._:/-]{2,119}",value):
        raise PaymentError("Enter a valid transaction reference (3–120 characters)")
    return value

def event(db,payment,actor,kind,now,detail=""):
    db.execute("INSERT INTO manual_payment_events(payment_id,actor_id,event,created_at,detail) VALUES(?,?,?,?,?)",
               (payment,actor,kind,now,detail))
    audit(db,actor,"manual_payment_"+kind+":"+payment)

def confirm(store,actor,*,email,plan,amount_pkr,method,reference,receipt_confirmed):
    if receipt_confirmed is not True:
        raise PaymentError("Confirm actual receipt of funds first")
    if plan not in ("PLUS","PRO") or amount_pkr!=billing.PLANS[plan]["price_pkr"] or method not in METHODS:
        raise PaymentError("Plan, amount or payment method is invalid")
    email=normalize_email(email)
    reference=clean_ref(reference)
    now=billing.timestamp()
    with store.tx() as db:
        admin(db,actor)
        account=db.execute("SELECT id FROM accounts WHERE email=? AND verified_at IS NOT NULL AND suspended=0",(email,)).fetchone()
        if account is None:
            raise PaymentError("A verified active customer account is required")
        owner=account["id"]
        if owner==actor:
            raise PaymentError("An administrator cannot confirm their own purchase")
        previous=db.execute("SELECT * FROM manual_payments WHERE method=? AND reference=?",(method,reference)).fetchone()
        if previous:
            if (previous["account_id"],previous["plan"],previous["amount_pkr"])!=(owner,plan,amount_pkr):
                raise PaymentConflict("Transaction reference has already been recorded")
            return dict(previous)
        if db.execute("SELECT 1 FROM manual_payments WHERE account_id=? AND status='confirmed' AND period_start>? AND access_end>period_start",(owner,now)).fetchone():
            raise PaymentConflict("A future paid period is already recorded; review it first")
        current,current_start,current_end=billing.period(db,owner,now)
        active=db.execute("""SELECT * FROM manual_payments WHERE account_id=? AND status='confirmed'
            AND period_start<=? AND access_end>? ORDER BY period_start DESC LIMIT 1""",(owner,now,now)).fetchone()
        # Same-plan renewal and downgrade are scheduled at the current paid expiry.
        # Upgrade purchases a fresh full-price month immediately; no proration.
        if current!="FREE" and RANK[plan]<=RANK[current]:
            start=current_end
        else:
            start=now
            if active:
                db.execute("UPDATE manual_payments SET access_end=? WHERE id=?",(now,active["id"]))
                event(db,active["id"],actor,"superseded",now,"Immediate upgrade; original receipt retained")
            elif current!="FREE":
                raise PaymentConflict("Legacy paid entitlement must be reconciled before upgrading")
        end=billing.month_at(start,1)
        payment=uuid.uuid4().hex
        db.execute("""INSERT INTO manual_payments(id,account_id,plan,amount_pkr,method,reference,status,
            confirmed_by,confirmed_at,period_start,period_end,access_end)
            VALUES(?,?,?,?,?,?,'confirmed',?,?,?,?,?)""",
            (payment,owner,plan,amount_pkr,method,reference,actor,now,start,end,end))
        # Disable the Phase 02 staging-only fallback as soon as real receipts exist.
        db.execute("UPDATE account_subscriptions SET plan='FREE',paid_start=NULL,paid_end=NULL WHERE account_id=?",(owner,))
        event(db,payment,actor,"confirmed",now)
        from .rewards import payment_confirmed
        payment_confirmed(db,payment)
        return dict(db.execute("SELECT * FROM manual_payments WHERE id=?",(payment,)).fetchone())

def reverse(store,actor,payment_id,*,kind,reference):
    if kind not in ("refunded","chargeback"):
        raise PaymentError("Invalid reversal type")
    reference=clean_ref(reference)
    now=billing.timestamp()
    with store.tx() as db:
        admin(db,actor)
        payment=db.execute("SELECT * FROM manual_payments WHERE id=?",(payment_id,)).fetchone()
        if not payment:
            raise PaymentError("Payment not found")
        if payment["status"]!="confirmed":
            if payment["status"]==kind and payment["reversal_reference"]==reference:
                return dict(payment)
            raise PaymentConflict("Payment already reversed")
        if db.execute("SELECT 1 FROM manual_payments WHERE method=? AND reversal_reference=? AND id<>?",(payment["method"],reference,payment_id)).fetchone():
            raise PaymentConflict("Reversal reference has already been recorded")
        access_end=max(payment["period_start"],min(now,payment["access_end"]))
        db.execute("""UPDATE manual_payments SET status=?,access_end=?,reversed_at=?,reversed_by=?,reversal_reference=?
            WHERE id=?""",(kind,access_end,now,actor,reference,payment_id))
        event(db,payment_id,actor,kind,now,reference)
        from .rewards import payment_reversed
        payment_reversed(db,payment_id,actor)
        return dict(db.execute("SELECT * FROM manual_payments WHERE id=?",(payment_id,)).fetchone())

def user_payments(store,owner):
    with store.tx() as db:
        return [dict(r) for r in db.execute("""SELECT id,plan,amount_pkr,status,confirmed_at,period_start,period_end,access_end
            FROM manual_payments WHERE account_id=? ORDER BY confirmed_at DESC,id DESC LIMIT 100""",(owner,))]

def admin_payments(store,actor,page,size):
    with store.tx() as db:
        admin(db,actor)
        rows=db.execute("""SELECT p.*,a.email FROM manual_payments p JOIN accounts a ON a.id=p.account_id
            ORDER BY p.confirmed_at DESC,p.id DESC LIMIT ? OFFSET ?""",(size+1,(page-1)*size)).fetchall()
        return {"items":[dict(r) for r in rows[:size]],"page":page,"has_more":len(rows)>size}
