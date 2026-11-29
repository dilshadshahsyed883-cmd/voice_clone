"""Phase 02 tests: registered data only; no real provider or audio."""
import concurrent.futures
import tempfile
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
import shutil

from fastapi.testclient import TestClient
from edge_tts import subscriptions as billing
from edge_tts.accounts import Accounts, COOKIE
from edge_tts.run import create_app
from edge_tts.store import Store, Capacity, Conflict

VOICE={"id":"ur-PK-UzmaNeural","name":"Uzma","locale":"ur-PK","language":"Urdu","country":"Pakistan","gender":"Female"}
PREMIUM={"id":"ja-JP-NanamiNeural","name":"Nanami","locale":"ja-JP","language":"Japanese","country":"Japan","gender":"Female"}

def uid(): return uuid.uuid4().hex
def epoch(y,m,d): return int(datetime(y,m,d,tzinfo=timezone.utc).timestamp())

def fixture_receipt(db,owner,plan,anchor):
    # Create an explicit receipt fixture, not a cached paid-plan flag.
    admin="acct-fixture-admin"
    db.execute("""INSERT OR IGNORE INTO accounts(id,email,name,password_hash,role,created_at,verified_at,referral_code)
        VALUES(?,?,?,?,?,?,?,?)""",(admin,"fixture-admin@example.com","Fixture admin","fixture-only","admin",anchor,anchor,"EDGEFIXTUREADMIN"))
    db.execute("INSERT OR IGNORE INTO account_subscriptions(account_id,assigned_at) VALUES(?,?)",(admin,anchor))
    end=billing.month_at(anchor,1)
    db.execute("""INSERT INTO manual_payments(id,account_id,plan,amount_pkr,method,reference,status,confirmed_by,confirmed_at,period_start,period_end,access_end)
        VALUES(?,?,?,?,?,?,'confirmed',?,?,?,?,?)""",(uid(),owner,plan,billing.PLANS[plan]["price_pkr"],"bank","FIX-"+uid(),admin,anchor,anchor,end,end))

def add_account(store, plan="FREE", anchor=None):
    owner="acct-"+uid()
    anchor=billing.timestamp()-10 if anchor is None else anchor
    with store.tx() as db:
        db.execute("""INSERT INTO accounts(id,email,name,password_hash,created_at,verified_at,referral_code)
            VALUES(?,?,?,?,?,?,?)""",(owner,owner+"@example.com","Test","fixture-only",anchor,anchor,"EDGE"+uid()))
        db.execute("INSERT INTO account_subscriptions(account_id,assigned_at) VALUES(?,?)",(owner,anchor))
        if plan!="FREE": fixture_receipt(db,owner,plan,anchor)
    return owner

class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store=Store(Path(self.temp.name),account_mode=True)
        self.owner=add_account(self.store)

    def submit(self,n=100,owner=None,rid=None,voice=VOICE):
        return self.store.submit(rid or uid(),"x"*n,voice,owner=owner or self.owner)

    def summary(self,owner=None):
        return self.store.subscription(owner or self.owner)

    def test_exact_plans(self):
        self.assertEqual(set(billing.PLANS),{"FREE","PLUS","PRO"})
        self.assertEqual([(p["price_pkr"],p["quota"]) for p in billing.PLANS.values()],
                         [(0,20000),(500,200000),(1500,None)])

    def test_reservation_consumption_failure_retry_delete(self):
        rid=uid()
        job=self.submit(12000,rid=rid)
        self.assertEqual(self.summary()["characters_reserved"],12000)
        self.assertEqual(self.submit(12000,rid=rid)["id"],job["id"])
        with self.assertRaises(billing.QuotaExceeded): self.submit(8001)
        self.store.claim()
        self.store.fail(job["id"],"test failure")
        self.assertEqual(self.summary()["characters_remaining"],20000)
        self.store.retry(job["id"],owner=self.owner)
        self.store.claim()
        self.store.finish(job["id"],1)
        self.store.finish(job["id"],1)
        self.assertEqual(self.summary()["characters_used"],12000)
        self.store.delete([job["id"]],owner=self.owner)
        self.assertEqual(self.summary()["characters_remaining"],8000)
        self.assertEqual([i["status"] for i in self.store.usage_history(self.owner,1,20)["items"]],["consumed","released"])

    def test_concurrent_reservations(self):
        def submit():
            try: return self.submit(11000)["id"]
            except billing.QuotaExceeded: return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:submit(),range(2)))
        self.assertEqual(sum(r is not None for r in results),1)
        self.assertEqual(self.summary()["characters_remaining"],9000)
        self.assertEqual(self.store.active_count(),1)

    def test_cancel_processing_after_drain_and_recover(self):
        job=self.submit(3000)
        self.store.claim()
        self.store.delete([job["id"]],owner=self.owner)
        self.assertEqual(self.summary()["characters_reserved"],3000)
        self.store.recover()
        self.assertEqual(self.summary()["characters_reserved"],0)
        self.assertEqual(self.summary()["characters_used"],0)
        nextjob=self.submit(4000)
        self.store.claim()
        self.store.recover()
        self.assertEqual(self.summary()["characters_reserved"],4000)
        self.assertEqual(self.store.claim()["id"],nextjob["id"])
        self.store.finish(nextjob["id"],1)
        self.assertEqual(self.summary()["characters_used"],4000)

    def test_month_end_leap_year_and_no_rollover(self):
        jan=epoch(2024,1,31); feb=epoch(2024,2,29); mar=epoch(2024,3,31)
        self.assertEqual(billing.free_period(jan,feb-1),(jan,feb))
        self.assertEqual(billing.free_period(jan,feb),(feb,mar))
        self.assertEqual(billing.month_at(epoch(2025,1,31),1),epoch(2025,2,28))
        owner=add_account(self.store,anchor=jan)
        with patch("edge_tts.subscriptions.timestamp",return_value=feb-1):
            j=self.submit(19000,owner)
            self.assertEqual(self.summary(owner)["characters_remaining"],1000)
        with patch("edge_tts.subscriptions.timestamp",return_value=feb):
            self.assertEqual(self.summary(owner)["characters_remaining"],20000)
            self.store.claim()
            self.store.finish(j["id"],1)
            self.assertEqual(self.summary(owner)["characters_used"],0)
            self.assertEqual(self.summary(owner)["characters_remaining"],20000)
        self.assertEqual(self.store.usage_history(owner,1,20)["items"][0]["cycle_start"],jan)

    def test_paid_expiry_fails_closed_and_voice_access(self):
        start=epoch(2024,1,31); end=epoch(2024,2,29)
        paid=add_account(self.store,"PLUS",start)
        with patch("edge_tts.subscriptions.timestamp",return_value=end-1):
            self.assertEqual(self.summary(paid)["character_quota"],200000)
            self.store.check_voice(paid,PREMIUM["id"])
            j=self.submit(200,paid,voice=PREMIUM)
        with patch("edge_tts.subscriptions.timestamp",return_value=end):
            self.assertEqual(self.summary(paid)["plan"],"FREE")
            self.assertEqual(self.summary(paid)["cycle_start"],end)
            self.assertEqual(self.summary(paid)["characters_remaining"],20000)
            with self.assertRaises(billing.EntitlementError): self.store.check_voice(paid,PREMIUM["id"])
            self.assertIsNone(self.store.claim())
            self.assertEqual(self.store.get(j["id"],owner=paid)["status"],"failed")
        with self.store.tx() as db:
            db.execute("UPDATE account_subscriptions SET plan='PRO' WHERE account_id=?",(self.owner,))
        self.assertEqual(self.summary()["plan"],"FREE")

    def test_pro_batch_atomic_and_idempotent(self):
        pro=add_account(self.store,"PRO")
        items=[(uid(),"a"*50,PREMIUM,0,0,0),(uid(),"b"*50,VOICE,0,0,0)]
        with self.assertRaises(billing.EntitlementError): self.store.submit_batch(items,owner=self.owner)
        with patch("edge_tts.subscriptions.PRO_24H_ADMISSION",90):
            with self.assertRaises(billing.QuotaExceeded): self.store.submit_batch(items,owner=pro)
        self.assertEqual(self.store.active_count(),0)
        self.assertEqual(self.summary(pro)["characters_reserved"],0)
        jobs=self.store.submit_batch(items,owner=pro)
        repeated=self.store.submit_batch(items,owner=pro)
        self.assertEqual([j["id"] for j in jobs],[j["id"] for j in repeated])
        self.assertEqual(self.summary(pro)["characters_reserved"],100)
        self.assertIsNone(self.summary(pro)["characters_remaining"])

    def test_pro_fair_use_counts_failed_attempts(self):
        pro=add_account(self.store,"PRO")
        with patch("edge_tts.subscriptions.PRO_24H_ADMISSION",100):
            job=self.submit(80,pro)
            self.store.claim()
            self.store.fail(job["id"],"failed")
            with self.assertRaises(billing.QuotaExceeded): self.store.retry(job["id"],owner=pro)
            with self.assertRaises(billing.QuotaExceeded): self.submit(21,pro)
        self.assertIsNone(self.summary(pro)["character_quota"])

    def test_queue_priority_and_bounded_starvation(self):
        pro=add_account(self.store,"PRO")
        plus=add_account(self.store,"PLUS")
        free=self.submit(1)
        middle=self.submit(1,plus)
        high=self.submit(1,pro)
        self.assertEqual(self.store.claim()["id"],high["id"])
        self.store.finish(high["id"],1)
        self.assertEqual(self.store.claim()["id"],middle["id"])
        self.store.finish(middle["id"],1)
        self.assertEqual(self.store.claim()["id"],free["id"])
        self.store.finish(free["id"],1)
        waiting=self.submit(1)
        later=[self.submit(1,add_account(self.store,"PRO")) for _ in range(10)]
        for _ in range(7):
            j=self.store.claim()
            self.assertNotEqual(j["id"],waiting["id"])
            self.store.finish(j["id"],1)
        self.assertEqual(self.store.claim()["id"],waiting["id"])

    def test_metadata_and_audio_retention_are_separate(self):
        plus=add_account(self.store,"PLUS")
        j=self.submit(100,plus)
        self.store.claim()
        self.store.finish(j["id"],1)
        complete=self.store.get(j["id"],owner=plus)
        self.assertAlmostEqual(complete["expires_at"]-billing.timestamp(),86400,delta=3)
        self.assertEqual(len(self.store.narration_history(plus,1,20)["items"]),1)
        self.store.expire_completed(complete["expires_at"])
        with patch("edge_tts.subscriptions.timestamp",return_value=complete["expires_at"]):
            history=self.store.narration_history(plus,1,20)["items"]
            self.assertEqual(len(history),1)
            self.assertEqual(history[0]["audio_available"],0)
        self.assertEqual(self.store.narration_history(self.owner,1,20)["items"],[])
        self.store.expire_completed(complete["expires_at"]+30*86400)
        with self.store.tx() as db: self.assertEqual(db.execute("SELECT COUNT(*) FROM narration_metadata").fetchone()[0],0)

    def test_request_id_cannot_be_reused_after_job_pruning(self):
        rid=uid()
        job=self.submit(500,rid=rid)
        self.store.claim();self.store.finish(job["id"],1)
        self.store.delete([job["id"]],owner=self.owner)
        with self.store.tx() as db:
            db.execute("UPDATE jobs SET deleted_at='2000-01-01T00:00:00+00:00' WHERE id=?",(job["id"],))
        self.store.prune_tombstone(job["id"])
        with self.assertRaises(billing.EntitlementError): self.submit(500,rid=rid)
        self.assertEqual(self.summary()["characters_used"],500)

class Catalog:
    async def list(self): return [VOICE,PREMIUM]
    async def require(self,id):
        for voice in await self.list():
            if voice["id"]==id: return voice
        raise ValueError("unknown")

class HttpTests(unittest.TestCase):
    def test_plans_private_entitlements_and_batch(self):
        with tempfile.TemporaryDirectory() as temp,patch("edge_tts.run.shutil.disk_usage",return_value=shutil._ntuple_diskusage(20*1024**3,0,20*1024**3)):
            outbox=[]
            app=create_app(Path(temp),catalog=Catalog(),start_worker=False,account_mode=True,
                           account_mailer=lambda *args:outbox.append(args))
            with TestClient(app,base_url="https://testserver") as c:
                self.assertEqual(len(c.get("/api/plans").json()["plans"]),3)
                self.assertEqual(c.get("/api/voices").status_code,401)
                self.assertEqual(c.get("/api/subscription").status_code,401)
                email="user@example.com"; password="sample-passphrase-123"
                self.assertEqual(c.post("/api/account/register",json={"name":"Test","email":email,"password":password}).status_code,202)
                self.assertEqual(c.post("/api/account/verification/confirm",json={"token":outbox[-1][-1]}).status_code,200)
                self.assertEqual(c.post("/api/account/login",json={"email":email,"password":password}).status_code,200)
                owner=c.get("/api/account/me").json()["id"]
                self.assertEqual([v["id"] for v in c.get("/api/voices").json()["voices"]],[VOICE["id"]])
                self.assertEqual(c.get("/api/voices/"+PREMIUM["id"]+"/preview").status_code,403)
                body={"request_id":str(uuid.uuid4()),"script":"x"*20000,"voice_id":VOICE["id"]}
                self.assertEqual(c.post("/api/jobs",json={**body,"voice_id":PREMIUM["id"]}).status_code,403)
                self.assertEqual(c.post("/api/jobs",json=body).status_code,202)
                self.assertEqual(c.post("/api/jobs",json={**body,"request_id":str(uuid.uuid4()),"script":"x"}).status_code,429)
                self.assertEqual(c.get("/api/subscription").json()["characters_remaining"],0)
                self.assertEqual(c.post("/api/jobs/batch",json={"items":[body]}).status_code,403)
                # Only test fixtures grant entitlement; no customer-facing plan activation.
                now=billing.timestamp()
                with app.state.store.tx() as db:
                    fixture_receipt(db,owner,"PRO",now)
                self.assertEqual(len(c.get("/api/voices").json()["voices"]),2)
                items=[{**body,"request_id":str(uuid.uuid4()),"script":"short","voice_id":PREMIUM["id"]},
                       {**body,"request_id":str(uuid.uuid4()),"script":"another"}]
                result=c.post("/api/jobs/batch",json={"items":items})
                self.assertEqual(result.status_code,202,result.text)
                self.assertEqual(c.post("/api/jobs/batch",json={"items":items}).json(),result.json())
                self.assertEqual(c.get("/api/subscription").json()["plan"],"PRO")
                self.assertEqual(c.get("/api/subscription/usage").status_code,200)
                self.assertEqual(c.get("/api/subscription/history").status_code,200)
