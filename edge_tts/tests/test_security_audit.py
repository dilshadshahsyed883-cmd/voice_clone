"""Integrated security regressions; no production services or credentials."""
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from edge_tts.run import create_app
from edge_tts.store import Store
from edge_tts import subscriptions as billing, manual_payments as payments, marketing
from edge_tts.accounts import provision_admin, totp_code, stamp

def uid(): return uuid.uuid4().hex

class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.mail=[]
        self.app=create_app(Path(self.tmp.name),start_worker=False,account_mode=True,account_mailer=lambda *args:self.mail.append(args))
        self.c=TestClient(self.app,base_url="https://testserver")
        self.c.__enter__()
        self.addCleanup(self.c.__exit__,None,None,None)
        self.pwd="sample-passphrase-123"

    def register(self,email):
        self.assertEqual(self.c.post("/api/account/register",json={"email":email,"name":"Test","password":self.pwd}).status_code,202)
        self.assertEqual(self.c.post("/api/account/verification/confirm",json={"token":self.mail[-1][-1]}).status_code,200)

    def login(self,email,**kw):
        r=self.c.post("/api/account/login",json={"email":email,"password":self.pwd,**kw})
        self.assertEqual(r.status_code,200,r.text)
        return self.c.get("/api/account/me").json()["id"]

    def test_validation_does_not_echo_secrets(self):
        for path,payload,secret in (
            ("/api/account/register",{"email":"test@example.com","name":"T","password":"secret1"},"secret1"),
            ("/api/account/password/reset",{"token":"my-private-token","password":self.pwd},"my-private-token"),
            ("/api/account/login",{"email":"test@example.com","password":self.pwd,"extra_secret":"private-extra-value"},"private-extra-value"),
        ):
            result=self.c.post(path,json=payload)
            self.assertEqual(result.status_code,422)
            self.assertNotIn(secret,result.text)
            self.assertNotIn(self.pwd,result.text)
            self.assertEqual(result.headers["cache-control"],"no-store")
        result=self.c.get("/")
        self.assertEqual(result.headers["x-frame-options"],"DENY")
        self.assertIn("frame-ancestors 'none'",result.headers["content-security-policy"])
        self.assertIn("https://accounts.google.com/gsi/client",result.headers["content-security-policy"])
        self.assertEqual(result.headers["cross-origin-opener-policy"],"same-origin-allow-popups")
        self.assertIn("max-age=31536000",result.headers["strict-transport-security"])

    def test_paid_cache_is_not_authority(self):
        self.register("user@example.com")
        owner=self.login("user@example.com")
        store=self.app.state.store
        t=billing.timestamp()
        with store.tx() as db:
            db.execute("UPDATE account_subscriptions SET plan='PRO',paid_start=?,paid_end=? WHERE account_id=?",(t-10,t+86400,owner))
        self.assertEqual(self.c.get("/api/subscription").json()["plan"],"FREE")
        self.assertEqual(self.c.get("/api/account/me").json()["plan"],"FREE")
        with self.assertRaisesRegex(RuntimeError,"Reconcile staging-only"):
            Store(Path(self.tmp.name),account_mode=True)

    def test_suspension_revokes_sessions_shares_and_queued_reservations(self):
        self.register("buyer@example.com")
        owner=self.login("buyer@example.com")
        token=self.c.cookies.get("__Host-edge_account")
        store=self.app.state.store
        voice={"id":"ur-PK-UzmaNeural","name":"Uzma"}
        completed=store.submit(uid(),"Test narration",voice,owner=owner)
        store.claim()
        store.finish(completed["id"],1)
        store.share(completed["id"],"A"*43,owner=owner)
        queued=store.submit(uid(),"Queued narration",voice,owner=owner)
        self.register("admin@example.com")
        secret=provision_admin(store,"admin@example.com")
        actor=self.login("admin@example.com",otp=totp_code(secret,stamp()//30))
        self.assertEqual(self.c.post("/api/admin/users/"+owner+"/suspend",json={"suspended":True}).status_code,200)
        with store.tx() as db:
            self.assertIsNone(db.execute("SELECT share_token FROM jobs WHERE id=?",(completed["id"],)).fetchone()[0])
            self.assertEqual(db.execute("SELECT status FROM jobs WHERE id=?",(queued["id"],)).fetchone()[0],"failed")
            self.assertEqual(db.execute("SELECT status FROM character_attempts WHERE job_id=?",(queued["id"],)).fetchone()[0],"released")
        self.assertEqual(self.c.get("/s/"+"A"*43).status_code,404)
        self.assertEqual(self.c.post("/api/admin/users/"+owner+"/suspend",json={"suspended":False}).status_code,200)
        self.c.cookies.set("__Host-edge_account",token)
        self.assertEqual(self.c.get("/api/account/me").status_code,401)

    def test_reversal_reference_cannot_be_reused(self):
        self.register("buyer@example.com")
        self.register("other@example.com")
        self.register("admin@example.com")
        secret=provision_admin(self.app.state.store,"admin@example.com")
        self.login("admin@example.com",otp=totp_code(secret,stamp()//30))
        ids=[]
        for n,email in enumerate(("buyer@example.com","other@example.com")):
            r=self.c.post("/api/admin/payments/confirm",json={"email":email,"plan":"PLUS","amount_pkr":500,"method":"bank","reference":"PAY-"+str(n),"receipt_confirmed":True})
            self.assertEqual(r.status_code,200,r.text)
            ids.append(r.json()["id"])
        payload={"kind":"refunded","reference":"REF-1"}
        self.assertEqual(self.c.post("/api/admin/payments/"+ids[0]+"/reverse",json=payload).status_code,200)
        self.assertEqual(self.c.post("/api/admin/payments/"+ids[0]+"/reverse",json=payload).status_code,200)
        self.assertEqual(self.c.post("/api/admin/payments/"+ids[1]+"/reverse",json=payload).status_code,409)
        with self.app.state.store.tx() as db:
            self.assertEqual(db.execute("SELECT status FROM manual_payments WHERE id=?",(ids[1],)).fetchone()[0],"confirmed")

class ConfigTests(unittest.TestCase):
    def test_invalid_mode_fails_closed(self):
        with patch.dict("os.environ",{"EDGE_TTS_ACCOUNT_MODE":"registred"}):
            with self.assertRaisesRegex(RuntimeError,"Invalid Edge account mode"):
                create_app()
