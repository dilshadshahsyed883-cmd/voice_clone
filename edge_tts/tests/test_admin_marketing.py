"""Phase 06 admin authorization, real metrics and campaign attribution."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from edge_tts import marketing, manual_payments as payments, subscriptions as billing
from edge_tts.accounts import provision_admin, totp_code, stamp
from edge_tts.run import create_app
from edge_tts.store import Store

class AdminMarketingTests(unittest.TestCase):
    def test_registered_admin_and_campaign_workflow(self):
        with tempfile.TemporaryDirectory() as temp:
            out=[]
            app=create_app(Path(temp),start_worker=False,account_mode=True,account_mailer=lambda *args:out.append(args))
            with TestClient(app,base_url="https://testserver") as c:
                self.assertIn("Turn your script",c.get("/").text)
                self.assertEqual(c.get("/admin").status_code,401)
                self.assertEqual(c.get("/api/admin/overview").status_code,401)
                pwd="sample-passphrase-123"
                def register(email,**kw):
                    self.assertEqual(c.post("/api/account/register",json={"name":"Test","email":email,"password":pwd,**kw}).status_code,202)
                    self.assertEqual(c.post("/api/account/verification/confirm",json={"token":out[-1][-1]}).status_code,200)
                def login(email,**kw):
                    self.assertEqual(c.post("/api/account/login",json={"email":email,"password":pwd,**kw}).status_code,200)
                register("admin@example.com")
                login("admin@example.com")
                self.assertEqual(c.get("/admin").status_code,403)
                secret=provision_admin(app.state.store,"admin@example.com")
                login("admin@example.com",otp=totp_code(secret,stamp()//30))
                self.assertEqual(c.get("/admin").status_code,200)
                self.assertEqual(c.get("/admin").text.count("data-admin-tab="),5)
                self.assertEqual(c.get("/admin/finance").status_code,200)
                campaign={"slug":"launch","source":"youtube","title":"Launch","enabled":True}
                self.assertEqual(c.post("/api/admin/marketing/campaign",json=campaign).status_code,200)
                t=billing.timestamp()
                banner={"text":"New plans","destination":"/pricing","enabled":True,"starts_at":t-10,"ends_at":t+300}
                self.assertEqual(c.post("/api/admin/marketing/banner",json={**banner,"destination":"javascript:alert(1)"}).status_code,400)
                self.assertEqual(c.post("/api/admin/marketing/banner",json=banner).status_code,200)
                self.assertEqual(c.get("/api/marketing/banner").json()["banner"]["text"],"New plans")
                visitor=TestClient(app,base_url="https://testserver")
                self.assertEqual(visitor.get("/?utm_source=youtube&utm_campaign=launch").status_code,200)
                self.assertEqual(visitor.get("/pricing?utm_source=bad&utm_campaign=launch").status_code,200)
                register("buyer@example.com",utm_source="youtube",utm_campaign="launch")
                p={"email":"buyer@example.com","plan":"PLUS","amount_pkr":500,"method":"bank","reference":"TX-600","receipt_confirmed":True}
                result=c.post("/api/admin/payments/confirm",json=p)
                self.assertEqual(result.status_code,200,result.text)
                d=c.get("/api/admin/marketing").json()["items"][0]
                self.assertEqual((d["visits"],d["registrations"],d["paid_customers"],d["revenue_pkr"]),(1,1,1,500))
                self.assertEqual(c.get("/api/admin/overview").json()["plans"]["PLUS"],1)
                users=c.get("/api/admin/users?q=buyer").json()["items"]
                self.assertEqual(len(users),1)
                self.assertEqual(users[0]["plan"],"PLUS")
                self.assertNotIn("password_hash",users[0])
                self.assertIn("buyer@example.com",c.get("/api/admin/export/users").text)
                self.assertEqual(c.post("/api/admin/users/"+users[0]["id"]+"/suspend",json={"suspended":True}).status_code,200)
                self.assertEqual(c.get("/api/admin/users?q=buyer").json()["items"][0]["suspended"],1)
                self.assertEqual(c.post("/api/admin/users/"+users[0]["id"]+"/suspend",json={"suspended":False}).status_code,200)
                self.assertTrue(c.get("/api/admin/audit").json()["items"])
                self.assertEqual(c.post("/api/admin/payments/"+result.json()["id"]+"/reverse",json={"kind":"refunded","reference":"REF-600"}).status_code,200)
                self.assertEqual(c.get("/api/admin/marketing").json()["items"][0]["revenue_pkr"],0)
                login("buyer@example.com")
                self.assertEqual(c.get("/api/admin/export/users").status_code,403)
                self.assertEqual(c.get("/api/admin/marketing").status_code,403)
                self.assertIn('id="script"',c.get("/").text)

    def test_anonymous_mode_keeps_generator(self):
        with tempfile.TemporaryDirectory() as temp:
            app=create_app(Path(temp),start_worker=False,account_mode=False)
            with TestClient(app,base_url="https://testserver") as c:
                self.assertIn('id="script"',c.get("/").text)
                self.assertEqual(c.get("/admin").status_code,404)
                self.assertEqual(c.get("/pricing").status_code,404)
