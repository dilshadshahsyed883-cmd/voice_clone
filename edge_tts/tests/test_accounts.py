import tempfile
import time
import unittest
import uuid
from pathlib import Path

from fastapi.testclient import TestClient
from edge_tts.accounts import COOKIE, provision_admin, totp_code, stamp
from edge_tts.run import create_app
from edge_tts.sessions import COOKIE_NAME, Sessions
from edge_tts.store import Store

class Catalog:
    async def list(self):
        return [{"id":"ur-PK-UzmaNeural","name":"Uzma","locale":"ur-PK","language":"Urdu","country":"Pakistan","gender":"Female"}]
    async def require(self,id):
        if id=="ur-PK-UzmaNeural":
            return (await self.list())[0]
        raise ValueError("unknown")

class AccountTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.outbox=[]
        self.app=create_app(self.root,catalog=Catalog(),start_worker=False,account_mode=True,
                            account_mailer=lambda email,purpose,token:self.outbox.append((email,purpose,token)))
        self.client=TestClient(self.app,base_url="https://testserver")
        self.client.__enter__()
        self.addCleanup(self.client.__exit__,None,None,None)
        self.password="sample-passphrase-123"
        self.email="demo@example.com"

    def post(self,path,body,status=200,client=None):
        r=(client or self.client).post("/api/account/"+path,json=body)
        self.assertEqual(r.status_code,status,r.text)
        return r

    def register(self,email=None):
        email=email or self.email
        self.post("register",{"name":"Demo Account","email":email,"password":self.password},202)
        return self.outbox[-1][2]

    def verify(self,token):
        return self.post("verification/confirm",{"token":token})

    def login(self,email=None,password=None,**kw):
        return self.post("login",{"email":email or self.email,"password":password or self.password,**kw})

    def test_registration_default_plan_and_code(self):
        token=self.register("DEMO@Example.COM")
        self.post("login",{"email":self.email,"password":self.password},401)
        self.verify(token)
        self.post("verification/confirm",{"token":token},400)
        self.login(remember=True)
        me=self.client.get("/api/account/me").json()
        self.assertEqual(me["email"],self.email)
        self.assertEqual(me["role"],"user")
        self.assertEqual(me["plan"],"FREE")
        self.assertEqual(me["free_monthly_quota"],20000)
        self.assertRegex(me["referral_code"],r"^EDGE[A-F0-9]{24}$")
        self.assertTrue(me["id"].startswith("acct-"))
        self.assertNotIn("password_hash",me)
        self.assertNotIn("admin_totp",me)
        self.assertEqual(self.client.get("/api/admin/session").status_code,403)
        self.assertEqual(self.client.get("/api/preferences").status_code,200)
        with self.app.state.store.tx() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],3)
            self.assertNotEqual(db.execute("SELECT password_hash FROM accounts").fetchone()[0],self.password)
            self.assertEqual(db.execute("SELECT count(*) FROM account_subscriptions").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT count(*) FROM account_tokens").fetchone()[0],0)

    def test_duplicate_registration_and_no_role_injection(self):
        token=self.register()
        self.post("register",{"name":"Different","email":"DEMO@EXAMPLE.COM","password":"attacker-password-123"},202)
        self.assertEqual(len(self.outbox),1)
        self.post("register",{"name":"Admin","email":"another@example.com","password":self.password,"role":"admin"},422)
        self.verify(token)
        self.login()
        self.assertEqual(self.client.get("/api/account/me").json()["name"],"Demo Account")
        self.post("login",{"email":self.email,"password":"attacker-password-123"},401)

    def test_session_isolation_and_logout_revocation(self):
        self.verify(self.register())
        response=self.login(remember=True)
        cookies=response.headers.get_list("set-cookie")
        account_cookie=next(c for c in cookies if c.startswith(COOKIE+"="))
        self.assertIn("HttpOnly",account_cookie)
        self.assertIn("Secure",account_cookie)
        self.assertIn("SameSite=lax",account_cookie)
        token=self.client.cookies.get(COOKIE)
        one=self.client.get("/api/account/me").json()
        other=TestClient(self.app,base_url="https://testserver")
        self.verify(self.register("other@example.com"))
        self.post("login",{"email":"other@example.com","password":self.password},client=other)
        two=other.get("/api/account/me").json()
        self.assertNotEqual(one["id"],two["id"])
        self.assertNotEqual(one["referral_code"],two["referral_code"])
        # Existing job ownership is reused, not transferred between accounts.
        store=self.app.state.store
        job=store.submit(str(uuid.uuid4()),"Private narration",{"id":"ur-PK-UzmaNeural","name":"Uzma"},owner=one["id"])
        self.assertEqual(self.client.get("/api/jobs/"+job["id"]).status_code,200)
        self.assertEqual(other.get("/api/jobs/"+job["id"]).status_code,404)
        self.post("logout",{})
        self.client.cookies.set(COOKIE,token)
        self.assertEqual(self.client.get("/api/account/me").status_code,401)
        self.assertEqual(self.client.get("/api/jobs").status_code,401)
        self.assertEqual(other.get("/api/account/me").status_code,200)

    def test_password_reset_revokes_every_session(self):
        self.verify(self.register())
        self.login()
        other=TestClient(self.app,base_url="https://testserver")
        self.post("login",{"email":self.email,"password":self.password},client=other)
        self.post("password/request",{"email":self.email},202)
        email,purpose,token=self.outbox[-1]
        self.assertEqual(purpose,"reset")
        self.post("verification/confirm",{"token":token},400)
        self.post("password/reset",{"token":token,"password":"new-password-456"})
        self.assertEqual(self.client.get("/api/account/me").status_code,401)
        self.assertEqual(other.get("/api/account/me").status_code,401)
        self.post("password/reset",{"token":token,"password":"new-password-789"},400)
        self.post("login",{"email":self.email,"password":self.password},401)
        self.login(password="new-password-456")

    def test_expired_tokens_and_sessions(self):
        token=self.register()
        with self.app.state.store.tx() as db:
            db.execute("UPDATE account_tokens SET expires_at=0")
        self.post("verification/confirm",{"token":token},400)
        self.post("verification/request",{"email":self.email},202)
        self.verify(self.outbox[-1][2])
        self.login()
        with self.app.state.store.tx() as db:
            db.execute("UPDATE account_sessions SET expires_at=0")
        self.assertEqual(self.client.get("/api/account/me").status_code,401)

    def test_old_cookie_is_not_a_registered_session(self):
        old=Sessions(self.app.state.store.session_key).issue()
        self.client.cookies.set(COOKIE_NAME,old)
        r=self.client.get("/api/session")
        self.assertEqual(r.json(),{"ok":False,"mode":"registered","account":None})
        self.assertIn("Max-Age=0",r.headers["set-cookie"])
        self.assertEqual(self.client.get("/api/jobs").status_code,401)
        self.assertEqual(self.client.get("/api/admin/session").status_code,401)

    def test_admin_provision_requires_mfa_and_revokes_old_sessions(self):
        self.verify(self.register())
        self.login()
        secret=provision_admin(self.app.state.store,self.email)
        self.assertEqual(self.client.get("/api/admin/session").status_code,401)
        self.post("login",{"email":self.email,"password":self.password},401)
        code=totp_code(secret,stamp()//30)
        self.login(otp=code)
        self.assertEqual(self.client.get("/api/admin/session").json()["role"],"admin")
        self.post("login",{"email":self.email,"password":self.password,"otp":code},401)
        with self.app.state.store.tx() as db:
            events=[r[0] for r in db.execute("SELECT event FROM account_audit")]
        self.assertIn("offline_admin_provisioned",events)

    def test_rate_limit_and_same_origin(self):
        for _ in range(8):
            self.post("login",{"email":self.email,"password":"wrong"},401)
        self.post("login",{"email":self.email,"password":"wrong"},429)
        r=self.client.post("/api/account/register",json={"name":"Demo","email":self.email,"password":self.password},headers={"Origin":"https://evil.example"})
        self.assertEqual(r.status_code,403)

    def test_account_page_and_assets(self):
        self.assertEqual(self.client.get("/account").status_code,200)
        self.assertIn("Recover password",self.client.get("/account").text)
        self.assertEqual(self.client.get("/static/account.js").status_code,200)
        self.assertEqual(self.client.get("/static/account.css").status_code,200)

class MigrationTests(unittest.TestCase):
    def test_existing_history_preserved_and_old_schema_refuses_registered_db(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            store=Store(root)
            owner=Sessions(store.session_key).owner(Sessions(store.session_key).issue())
            job=store.submit(str(uuid.uuid4()),"Existing anonymous data",{"id":"ur-PK-UzmaNeural","name":"Uzma"},owner=owner)
            with self.assertRaisesRegex(RuntimeError,"Drain anonymous"):
                Store(root,account_mode=True)
            store.claim()
            store.finish(job["id"],1)
            registered=Store(root,account_mode=True)
            self.assertEqual(registered.get(job["id"],owner=owner)["script"],"Existing anonymous data")
            self.assertEqual(registered.active_count(),0)
            with self.assertRaisesRegex(RuntimeError,"Unsupported Edge database schema"):
                Store(root)
            Store(root,account_mode=True)
