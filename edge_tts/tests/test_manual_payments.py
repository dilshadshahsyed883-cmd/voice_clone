"""Manual payment tests; no real transfers or external gateway."""
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
from datetime import datetime, timezone

from fastapi.testclient import TestClient
from edge_tts import manual_payments as payments, subscriptions as billing
from edge_tts.accounts import provision_admin, totp_code, stamp
from edge_tts.run import create_app
from edge_tts.store import Store

def epoch(y,m,d):
    return int(datetime(y,m,d,tzinfo=timezone.utc).timestamp())

def account(store,email,role="user"):
    owner="acct-"+uuid.uuid4().hex
    start=epoch(2025,1,1)
    with store.tx() as db:
        db.execute("""INSERT INTO accounts(id,email,name,password_hash,role,created_at,verified_at,referral_code)
                   VALUES(?,?,?,?,?,?,?,?)""",(owner,email,"Test","fixture-only",role,start,start,"EDGE"+uuid.uuid4().hex))
        db.execute("INSERT INTO account_subscriptions(account_id,assigned_at) VALUES(?,?)",(owner,start))
    return owner

class ManualTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store=Store(Path(self.temp.name),account_mode=True)
        self.actor=account(self.store,"admin@example.com","admin")
        self.email="customer@example.com"
        self.owner=account(self.store,self.email)
        self.t=epoch(2026,1,31)

    def buy(self,plan="PLUS",reference="TX-100",**changes):
        body=dict(email=self.email,plan=plan,amount_pkr=billing.PLANS[plan]["price_pkr"],method="bank",
                  reference=reference,receipt_confirmed=True)
        body.update(changes)
        return payments.confirm(self.store,self.actor,**body)

    def summary(self,t):
        with self.store.tx() as db: return billing.summary(db,self.owner,t)

    def test_confirmation_idempotency_and_price(self):
        with patch("edge_tts.subscriptions.timestamp",return_value=self.t):
            with self.assertRaises(payments.PaymentError): self.buy(receipt_confirmed=False)
            with self.assertRaises(payments.PaymentError): self.buy(amount_pkr=1)
            self.assertEqual(self.summary(self.t)["plan"],"FREE")
            p=self.buy()
            self.assertEqual(self.buy(reference="tx-100")["id"],p["id"])
            self.assertEqual(self.summary(self.t)["plan"],"PLUS")
            self.assertEqual(p["period_end"],epoch(2026,2,28))
            with self.assertRaises(payments.PaymentConflict): self.buy("PRO")
            with self.store.tx() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM manual_payments").fetchone()[0],1)
                self.assertEqual(db.execute("SELECT count(*) FROM manual_payment_events").fetchone()[0],1)
        self.assertEqual(self.summary(p["period_end"])["plan"],"FREE")

    def test_renewal_and_downgrade_schedule(self):
        with patch("edge_tts.subscriptions.timestamp",return_value=self.t):
            p=self.buy("PRO")
        with patch("edge_tts.subscriptions.timestamp",return_value=self.t+86400):
            q=self.buy("PLUS","TX-101")
            self.assertEqual(q["period_start"],p["period_end"])
            self.assertEqual(self.summary(self.t+86400)["plan"],"PRO")
            self.assertEqual(self.summary(self.t+86400)["scheduled_plan"]["plan"],"PLUS")
            with self.assertRaises(payments.PaymentConflict): self.buy("PRO","TX-102")
        self.assertEqual(self.summary(q["period_start"])["plan"],"PLUS")
        self.assertEqual(self.summary(q["period_end"])["plan"],"FREE")
        self.assertFalse(self.summary(q["period_start"])["auto_renewal"])

    def test_upgrade_and_refund_do_not_resurrect_old_entitlement(self):
        with patch("edge_tts.subscriptions.timestamp",return_value=self.t):
            first=self.buy()
        with patch("edge_tts.subscriptions.timestamp",return_value=self.t+86400):
            second=self.buy("PRO","TX-102")
        with patch("edge_tts.subscriptions.timestamp",return_value=self.t+2*86400):
            self.assertEqual(self.summary(self.t+2*86400)["plan"],"PRO")
            refunded=payments.reverse(self.store,self.actor,second["id"],kind="refunded",reference="REF-123")
            self.assertEqual(payments.reverse(self.store,self.actor,second["id"],kind="refunded",reference="ref-123"),refunded)
            self.assertEqual(self.summary(self.t+2*86400)["plan"],"FREE")
            self.assertEqual(self.buy("PRO","TX-102")["status"],"refunded")
            with self.assertRaises(payments.PaymentConflict):
                payments.reverse(self.store,self.actor,second["id"],kind="chargeback",reference="CH-123")
        with self.store.tx() as db:
            self.assertEqual(db.execute("SELECT access_end FROM manual_payments WHERE id=?",(first["id"],)).fetchone()[0],self.t+86400)
            self.assertEqual(db.execute("SELECT count(*) FROM manual_payment_events").fetchone()[0],4)

    def test_admin_only_and_customer_isolation(self):
        with patch("edge_tts.subscriptions.timestamp",return_value=self.t):
            with self.assertRaises(payments.PaymentError):
                payments.confirm(self.store,self.owner,email=self.email,plan="PLUS",amount_pkr=500,method="bank",
                                 reference="TX-200",receipt_confirmed=True)
            p=self.buy()
            other=account(self.store,"other@example.com")
            self.assertEqual(payments.user_payments(self.store,other),[])
            self.assertEqual(payments.user_payments(self.store,self.owner)[0]["id"],p["id"])
            self.assertNotIn("reference",payments.user_payments(self.store,self.owner)[0])
            with self.assertRaises(payments.PaymentError): payments.admin_payments(self.store,self.owner,1,50)
            self.assertEqual(payments.admin_payments(self.store,self.actor,1,50)["items"][0]["id"],p["id"])

class HttpTests(unittest.TestCase):
    def test_manual_contact_and_admin_authorization(self):
        with tempfile.TemporaryDirectory() as temp:
            outbox=[]
            app=create_app(Path(temp),start_worker=False,account_mode=True,account_mailer=lambda *args:outbox.append(args))
            with TestClient(app,base_url="https://testserver") as c:
                self.assertEqual(c.get("/api/payment/contact").json()["url"],"https://wa.me/923442277804")
                self.assertEqual(c.get("/api/admin/payments").status_code,401)
                self.assertEqual(c.get("/admin/finance").status_code,401)
                pwd="sample-passphrase-123"
                def register(email):
                    self.assertEqual(c.post("/api/account/register",json={"name":"Test","email":email,"password":pwd}).status_code,202)
                    self.assertEqual(c.post("/api/account/verification/confirm",json={"token":outbox[-1][-1]}).status_code,200)
                register("buyer@example.com")
                register("admin@example.com")
                self.assertEqual(c.post("/api/account/login",json={"email":"buyer@example.com","password":pwd}).status_code,200)
                body={"email":"buyer@example.com","plan":"PLUS","amount_pkr":500,"method":"bank","reference":"TX-101","receipt_confirmed":True}
                self.assertEqual(c.post("/api/admin/payments/confirm",json=body).status_code,403)
                self.assertEqual(c.get("/api/subscription").json()["plan"],"FREE")
                secret=provision_admin(app.state.store,"admin@example.com")
                self.assertEqual(c.post("/api/account/login",json={"email":"admin@example.com","password":pwd,"otp":totp_code(secret,stamp()//30)}).status_code,200)
                self.assertEqual(c.get("/admin/finance").status_code,200)
                result=c.post("/api/admin/payments/confirm",json=body)
                self.assertEqual(result.status_code,200,result.text)
                self.assertEqual(c.post("/api/admin/payments/confirm",json=body).json()["id"],result.json()["id"])
                self.assertEqual(c.post("/api/account/login",json={"email":"buyer@example.com","password":pwd}).status_code,200)
                self.assertEqual(c.get("/api/subscription").json()["plan"],"PLUS")
                self.assertEqual(len(c.get("/api/account/payments").json()["items"]),1)
                self.assertEqual(c.get("/api/admin/payments").status_code,403)
