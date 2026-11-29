"""Phase 04 rewards and wallet tests (disposable registered-mode SQLite)."""
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
from edge_tts import rewards, manual_payments as payments, subscriptions as billing
from edge_tts.accounts import provision_admin, totp_code, stamp
from edge_tts.run import create_app
from edge_tts.store import Store

def uid(): return uuid.uuid4().hex
VOICE={"id":"ur-PK-UzmaNeural","name":"Uzma"}

class RewardTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store=Store(Path(self.tmp.name),account_mode=True)
        self.time=billing.timestamp()
        self.clock=patch("edge_tts.subscriptions.timestamp",side_effect=lambda:self.time)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.admin=self.account("admin@example.com","admin")
        self.partner=self.account("partner@example.com")

    def account(self,email,role="user",verified=True):
        owner="acct-"+uid()
        with self.store.tx() as db:
            db.execute("""INSERT INTO accounts(id,email,name,password_hash,role,created_at,verified_at,referral_code)
                VALUES(?,?,?,?,?,?,?,?)""",(owner,email,"Test","fixture-only",role,self.time,self.time if verified else None,"EDGE"+uid().upper()))
            db.execute("INSERT INTO account_subscriptions(account_id,assigned_at) VALUES(?,?)",(owner,self.time))
        return owner

    def code(self,owner):
        with self.store.tx() as db:
            return db.execute("SELECT referral_code FROM accounts WHERE id=?",(owner,)).fetchone()[0]

    def customer(self,n,kind="referral",code=None):
        email="buyer"+str(n)+"@example.com"
        owner=self.account(email)
        with self.store.tx() as db:
            rewards.attribute(db,owner,kind,code or self.code_safe(db,self.partner))
            rewards.verified(db,owner)
        return owner,email

    @staticmethod
    def code_safe(db,owner):
        return db.execute("SELECT referral_code FROM accounts WHERE id=?",(owner,)).fetchone()[0]

    def buy(self,email,n,plan="PRO"):
        return payments.confirm(self.store,self.admin,email=email,plan=plan,amount_pkr=billing.PLANS[plan]["price_pkr"],
                                method="bank",reference="TX-"+str(n),receipt_confirmed=True)

    def wallet(self,owner=None):
        return rewards.dashboard(self.store,owner or self.partner)["wallet"]

    def approve(self,p):
        rewards.review_commission(self.store,self.admin,p["id"],"approved")

    def test_referral_bonus_and_duplicate_attribution(self):
        customer,email=self.customer(1)
        self.assertEqual(self.store.subscription(customer)["character_quota"],22000)
        self.assertEqual(self.store.subscription(customer)["referral_bonus_characters"],2000)
        with self.store.tx() as db:
            rewards.attribute(db,customer,"referral",self.code_safe(db,self.admin))
            rewards.verified(db,customer)
            self.assertEqual(db.execute("SELECT partner_id FROM reward_attributions WHERE customer_id=?",(customer,)).fetchone()[0],self.partner)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM referral_bonuses").fetchone()[0],1)
            rewards.attribute(db,self.partner,"referral",self.code_safe(db,self.partner))
            self.assertIsNone(db.execute("SELECT 1 FROM reward_attributions WHERE customer_id=?",(self.partner,)).fetchone())
        self.store.submit(uid(),"x"*20000,VOICE,owner=customer)
        self.store.submit(uid(),"x"*2000,VOICE,owner=customer)
        self.assertEqual(self.store.subscription(customer)["characters_remaining"],0)
        with self.assertRaises(billing.QuotaExceeded): self.store.submit(uid(),"x",VOICE,owner=customer)
        self.time=billing.month_at(self.time,1)
        self.assertEqual(self.store.subscription(customer)["character_quota"],20000)

    def test_confirmed_payment_pending_approval_and_reversal(self):
        owner,email=self.customer(2)
        p=self.buy(email,2,"PLUS")
        self.assertEqual(self.buy(email,2,"PLUS")["id"],p["id"])
        self.assertEqual(self.wallet()["pending_minor"],10000)
        self.assertEqual(self.wallet()["available_minor"],0)
        with self.assertRaises(rewards.RewardConflict): self.approve(p)
        self.time+=rewards.HOLD_SECONDS
        self.approve(p);self.approve(p)
        self.assertEqual(self.wallet()["available_minor"],10000)
        payments.reverse(self.store,self.admin,p["id"],kind="refunded",reference="REF-2")
        payments.reverse(self.store,self.admin,p["id"],kind="refunded",reference="REF-2")
        self.assertEqual(self.wallet()["available_minor"],0)
        with self.store.tx() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reward_commissions").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM wallet_ledger").fetchone()[0],2)
        self.assertEqual(rewards.dashboard(self.store,self.partner)["referral"]["reversed_minor"],10000)

    def test_affiliate_approval_clicks_exclusive_commission(self):
        rewards.apply(self.store,self.partner,"YouTube","https://example.com/channel","creator@example.com")
        d=rewards.dashboard(self.store,self.partner)
        self.assertEqual(d["affiliate"]["status"],"pending")
        self.assertIsNone(d["affiliate"]["code"])
        rewards.affiliate_review(self.store,self.admin,self.partner,"approved")
        code=rewards.dashboard(self.store,self.partner)["affiliate"]["code"]
        self.assertTrue(code)
        self.assertTrue(rewards.affiliate_click(self.store,code))
        self.assertFalse(rewards.affiliate_click(self.store,"BAD"))
        owner,email=self.customer(3,"affiliate",code)
        self.assertEqual(self.store.subscription(owner)["character_quota"],20000)
        p=self.buy(email,3)
        d=rewards.dashboard(self.store,self.partner)
        self.assertEqual(d["affiliate"]["clicks"],1)
        self.assertEqual(d["affiliate"]["paid_conversions"],1)
        self.assertEqual(d["affiliate"]["pending_minor"],30000)
        self.assertEqual(d["referral"]["pending_minor"],0)
        rewards.affiliate_review(self.store,self.admin,self.partner,"suspended")
        self.assertFalse(rewards.affiliate_click(self.store,code))
        self.time+=rewards.HOLD_SECONDS
        with self.assertRaises(rewards.RewardConflict): self.approve(p)

    def test_withdrawals_atomic_and_debt_after_paid_refund(self):
        p=[]
        for n in (4,5):
            owner,email=self.customer(n)
            p.append(self.buy(email,n))
        self.time+=rewards.HOLD_SECONDS
        for receipt in p: self.approve(receipt)
        self.assertEqual(self.wallet()["available_minor"],60000)
        def ask(_):
            try: return rewards.request_withdrawal(self.store,self.partner,50000,"bank",uid())
            except rewards.RewardConflict: return None
        with ThreadPoolExecutor(max_workers=2) as ex:
            results=list(ex.map(ask,range(2)))
        w=[x for x in results if x]
        self.assertEqual(len(w),1)
        w=w[0]
        self.assertEqual(self.wallet()["available_minor"],10000)
        self.assertEqual(self.wallet()["reserved_minor"],50000)
        again=rewards.request_withdrawal(self.store,self.partner,50000,"bank",w["request_id"])
        self.assertEqual(again["id"],w["id"])
        with self.assertRaises(rewards.RewardConflict): rewards.review_withdrawal(self.store,self.admin,w["id"],"paid","PAYOUT-1")
        rewards.review_withdrawal(self.store,self.admin,w["id"],"approved")
        rewards.review_withdrawal(self.store,self.admin,w["id"],"paid","PAYOUT-1")
        rewards.review_withdrawal(self.store,self.admin,w["id"],"paid","PAYOUT-1")
        self.assertEqual(self.wallet()["paid_minor"],50000)
        payments.reverse(self.store,self.admin,p[0]["id"],kind="chargeback",reference="CH-4")
        self.assertEqual(self.wallet()["deficit_minor"],20000)
        self.assertEqual(self.wallet()["available_minor"],0)
        with self.assertRaises(rewards.RewardConflict): rewards.request_withdrawal(self.store,self.partner,50000,"bank",uid())

    def test_reject_releases_reserve_and_block_prevents_rewards(self):
        for n in (6,7):
            owner,email=self.customer(n)
            p=self.buy(email,n)
            self.time+=rewards.HOLD_SECONDS
            self.approve(p)
        w=rewards.request_withdrawal(self.store,self.partner,50000,"jazzcash",uid())
        rewards.review_withdrawal(self.store,self.admin,w["id"],"rejected")
        rewards.review_withdrawal(self.store,self.admin,w["id"],"rejected")
        self.assertEqual(self.wallet()["available_minor"],60000)
        rewards.block_referral(self.store,self.admin,self.partner,True)
        owner,email=self.customer(8)
        self.assertEqual(self.store.subscription(owner)["character_quota"],20000)
        self.buy(email,8)
        self.assertEqual(self.wallet()["pending_minor"],0)
        self.assertFalse(rewards.dashboard(self.store,self.partner)["referral_enabled"])

class HttpTests(unittest.TestCase):
    def test_register_link_and_admin_guard(self):
        with tempfile.TemporaryDirectory() as temp:
            outbox=[]
            app=create_app(Path(temp),start_worker=False,account_mode=True,account_mailer=lambda *args:outbox.append(args))
            with TestClient(app,base_url="https://testserver") as c:
                self.assertEqual(c.get("/api/account/rewards").status_code,401)
                pwd="sample-passphrase-123"
                def register(email,**extra):
                    r=c.post("/api/account/register",json={"name":"Test","email":email,"password":pwd,**extra})
                    self.assertEqual(r.status_code,202,r.text)
                    self.assertEqual(c.post("/api/account/verification/confirm",json={"token":outbox[-1][-1]}).status_code,200)
                register("partner@example.com")
                self.assertEqual(c.post("/api/account/login",json={"email":"partner@example.com","password":pwd}).status_code,200)
                d=c.get("/api/account/rewards").json()
                self.assertEqual(d["affiliate"]["status"],None)
                register("buyer@example.com",attribution_kind="referral",attribution_code=d["referral_code"])
                self.assertEqual(c.post("/api/account/login",json={"email":"buyer@example.com","password":pwd}).status_code,200)
                self.assertEqual(c.get("/api/subscription").json()["character_quota"],22000)
                self.assertEqual(c.get("/api/admin/rewards/commissions").status_code,403)
                self.assertEqual(c.post("/api/account/withdrawals",json={"amount_minor":50000,"method":"bank","request_id":str(uuid.uuid4())}).status_code,409)
                self.assertEqual(c.post("/api/admin/commissions/"+uid()+"/review",json={"decision":"approved"}).status_code,403)
