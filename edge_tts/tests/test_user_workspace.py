"""Phase 05 workspace layout and account API tests."""
import re
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from edge_tts.run import create_app
from edge_tts.store import Store, Missing, Conflict
from edge_tts import subscriptions as billing

WEB=Path(__file__).resolve().parents[1]/"web"

class LayoutTests(unittest.TestCase):
    def test_exact_four_workspace_destinations(self):
        index=(WEB/"index.html").read_text()
        account=(WEB/"account.html").read_text()
        nav=index[index.index('<nav class="navigation"'):index.index('</nav>')]
        self.assertEqual(nav.count('workspace-nav-item'),4)
        self.assertIn('id="registered-nav" hidden',nav)
        accountnav=account[account.index('<nav id="workspace-navigation"'):account.index('</nav>')]
        self.assertEqual(accountnav.count('workspace-nav-item'),4)
        for tab in ("subscription","rewards","settings"):
            self.assertIn('/account?tab='+tab,nav)
            self.assertIn('id="view-'+tab+'"',account)
        self.assertIn('id="workspace-navigation" class="navigation" aria-label="Workspace" hidden',account)
        self.assertEqual(account.count('data-reward-tab='),3)
        self.assertIn('id="batch-open" type="button" hidden',index)
        self.assertIn('id="extended-history" class="extended-history" hidden',index)
        self.assertIn('id="settings-tab"',index)
        self.assertIn('id="history-tab"',index)

    def test_all_referenced_elements_exist(self):
        for page,script in (("index.html","app.js"),("account.html","account.js")):
            html=(WEB/page).read_text()
            js=(WEB/script).read_text()
            ids=re.findall(r'\bid="([^"]+)"',html)
            self.assertEqual(len(ids),len(set(ids)),page+" duplicate IDs")
            # Legacy app.js also builds some dynamic dialogs; check the literal
            # Phase 05 account UI identifiers, which are all statically mounted.
            if page=="account.html":
                for id in re.findall(r'\$\("([a-zA-Z0-9_-]+)"\)',js):
                    self.assertIn(id,ids)
            else:
                for id in ("batch-dialog","batch-form","batch-scripts","archive-list","archive-prev","archive-next","generator-quota"):
                    self.assertIn(id,ids)

class AccountSettingsTests(unittest.TestCase):
    def test_profile_and_logout_all_devices(self):
        with tempfile.TemporaryDirectory() as temp:
            mail=[]
            app=create_app(Path(temp),start_worker=False,account_mode=True,account_mailer=lambda *args:mail.append(args))
            with TestClient(app,base_url="https://testserver") as c:
                self.assertEqual(c.get("/account?tab=rewards").status_code,200)
                self.assertEqual(c.get("/static/workspace.css").status_code,200)
                self.assertEqual(c.post("/api/account/profile",json={"name":"Changed"}).status_code,401)
                self.assertEqual(c.post("/api/account/logout-all",json={}).status_code,401)
                email="workspace@example.com";password="sample-passphrase-123"
                self.assertEqual(c.post("/api/account/register",json={"name":"Old name","email":email,"password":password}).status_code,202)
                self.assertEqual(c.post("/api/account/verification/confirm",json={"token":mail[-1][-1]}).status_code,200)
                def login(client):
                    self.assertEqual(client.post("/api/account/login",json={"email":email,"password":password}).status_code,200)
                login(c)
                other=TestClient(app,base_url="https://testserver")
                login(other)
                self.assertEqual(c.post("/api/account/profile",json={"name":"New  name"}).json(),{"name":"New name"})
                self.assertEqual(other.get("/api/account/me").json()["name"],"New name")
                self.assertEqual(c.post("/api/account/profile",json={"name":" ","role":"admin"}).status_code,422)
                self.assertEqual(c.post("/api/account/profile",json={"name":"  "}).status_code,400)
                self.assertEqual(c.post("/api/account/logout-all",json={}).status_code,200)
                self.assertEqual(c.get("/api/account/me").status_code,401)
                self.assertEqual(other.get("/api/account/me").status_code,401)

    def test_delete_expired_metadata_only_and_owner_isolation(self):
        with tempfile.TemporaryDirectory() as temp:
            store=Store(Path(temp),account_mode=True)
            now=billing.timestamp()
            with store.tx() as db:
                for owner in ("acct-one","acct-two"):
                    db.execute("""INSERT INTO accounts(id,email,name,password_hash,created_at,verified_at,referral_code)
                               VALUES(?,?,?,?,?,?,?)""",(owner,owner+"@example.com","Test","fixture",now,now,"EDGE"+owner))
                    db.execute("INSERT INTO account_subscriptions(account_id,assigned_at) VALUES(?,?)",(owner,now))
                db.execute("INSERT INTO narration_metadata VALUES(?,?,?,?,?,?,?)",("expired","acct-one","Old title","voice",100,now-1000,now+1000))
            with self.assertRaises(Missing):store.delete_archived_history("expired","acct-two")
            store.delete_archived_history("expired","acct-one")
            with self.assertRaises(Missing):store.delete_archived_history("expired","acct-one")
            with store.tx() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM narration_metadata").fetchone()[0],0)
