"""Actual Chromium smoke against an isolated local FastAPI server; no upstream TTS."""
import tempfile
import threading
import time
import uuid
from pathlib import Path
from unittest.mock import patch
import shutil
import uvicorn
from playwright.sync_api import sync_playwright, expect
from edge_tts.run import create_app
from edge_tts.accounts import provision_admin, stamp, totp_code
from edge_tts import manual_payments as payments

BASE="http://localhost:18875"
VOICE={"id":"ur-PK-UzmaNeural","name":"Uzma","locale":"ur-PK","language":"Urdu","country":"Pakistan","gender":"Female"}
PREMIUM={"id":"ja-JP-NanamiNeural","name":"Nanami","locale":"ja-JP","language":"Japanese","country":"Japan","gender":"Female"}
class Catalog:
    async def list(self): return [VOICE,PREMIUM]
    async def require(self,id):
        for v in await self.list():
            if v["id"]==id:return v
        raise ValueError("Unknown voice")

def serve(app,fn):
    server=uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",port=18875,log_level="warning",access_log=False))
    thread=threading.Thread(target=server.run,daemon=True)
    thread.start()
    try:
        for _ in range(200):
            if server.started: break
            if not thread.is_alive(): raise RuntimeError("Test server exited")
            time.sleep(.05)
        assert server.started
        fn()
    finally:
        server.should_exit=True
        thread.join(10)
        assert not thread.is_alive(),"Server did not stop"

def registered(browser):
    with tempfile.TemporaryDirectory() as tmp:
        mail=[]
        app=create_app(Path(tmp),public_origin=BASE,catalog=Catalog(),start_worker=False,account_mode=True,account_mailer=lambda *args:mail.append(args))
        def run():
            ctx=browser.new_context(viewport={"width":1280,"height":800})
            page=ctx.new_page()
            errors=[]
            page.on("pageerror",lambda e:errors.append(str(e)))
            page.goto(BASE)
            expect(page.locator("#headline")).to_be_visible()
            page.locator('header a[href*="mode=register"]').click()
            expect(page.locator("#heading")).to_have_text("Create account")
            for field,value in [("name","Browser Test"),("email","browser@example.com"),("password","browser-password-123")]:
                page.locator("#"+field).fill(value)
            page.locator("#submit").click()
            expect(page.locator("#heading")).to_have_text("Verify email")
            page.locator("#token").fill(mail[-1][-1])
            page.locator("#submit").click()
            expect(page.locator("#heading")).to_have_text("Sign in")
            page.locator("#email").fill("browser@example.com")
            page.locator("#password").fill("browser-password-123")
            page.locator("#submit").click()
            expect(page.locator("#registered-nav a").first).to_be_visible()
            expect(page.locator("#generator-quota")).to_contain_text("20,000")
            expect(page.locator("#batch-open")).to_be_hidden()
            page.locator("#pick-voice").click()
            expect(page.locator(".voice-choice")).to_have_count(1)
            page.locator(".voice-choice").first.click()
            page.locator("#script").fill("A browser smoke test")
            page.locator("#generate").click()
            expect(page.locator("#history-list")).to_contain_text("Queued",ignore_case=True)
            page.locator('#registered-nav a[href*="subscription"]').click()
            expect(page.locator("#plan")).to_contain_text("FREE")
            expect(page.locator("#plan-grid .plan-card")).to_have_count(3)
            page.locator('[data-workspace-tab="rewards"]').click()
            expect(page.locator("#ref-link")).to_have_value(__import__("re").compile(r".*ref=EDGE"))
            page.locator('[data-reward-tab="wallet"]').click()
            expect(page.locator("#wallet-stats")).to_contain_text("Rs. 0")
            page.locator('[data-workspace-tab="settings"]').click()
            page.locator("#profile-name").fill("Updated Name")
            page.locator("#profile-form button").click()
            expect(page.locator("#settings-message")).to_have_text("Profile saved.")
            page.set_viewport_size({"width":390,"height":844})
            expect(page.locator("#workspace-navigation .workspace-nav-item")).to_have_count(4)
            expect(page.locator("#workspace-navigation")).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+2"),"Mobile horizontal page overflow"
            page.locator("#logout").click()
            expect(page.locator("#heading")).to_have_text("Sign in")
            assert not errors,errors
            ctx.close()
            # Independent admin context, real auth API and protected admin UI.
            admin=browser.new_context(viewport={"width":1280,"height":800})
            ap=admin.new_page(); admin_errors=[]
            ap.on("pageerror",lambda e:admin_errors.append(str(e)))
            def post(path,body):
                r=admin.request.post(BASE+"/api/"+path,data=body)
                assert r.ok,(path,r.status,r.text())
                return r.json()
            post("account/register",{"email":"admin@example.com","name":"Admin","password":"browser-password-123"})
            post("account/verification/confirm",{"token":mail[-1][-1]})
            secret=provision_admin(app.state.store,"admin@example.com")
            post("account/login",{"email":"admin@example.com","password":"browser-password-123","otp":totp_code(secret,stamp()//30)})
            ap.goto(BASE+"/admin")
            expect(ap.locator("[data-admin-tab]")).to_have_count(5)
            expect(ap.locator("#admin-view")).to_contain_text("Business summary")
            ap.locator('[data-admin-tab="finance"]').click()
            expect(ap.locator("#receipt-email")).to_be_visible()
            ap.locator("#receipt-email").fill("browser@example.com")
            ap.locator("#receipt-plan").select_option("PRO")
            ap.locator("#receipt-ref").fill("BROWSER-001")
            ap.locator("#receipt-confirmed").check()
            ap.get_by_role("button",name="Confirm receipt and activate").click()
            expect(ap.locator("#admin-message")).to_have_text("Receipt recorded.")
            ap.locator('[data-admin-tab="marketing"]').click()
            expect(ap.get_by_role("button",name="Campaigns")).to_be_visible()
            ap.get_by_role("button",name="Campaigns").click()
            expect(ap.locator("#campaign-slug")).to_be_visible()
            ap.locator('[data-admin-tab="settings"]').click()
            expect(ap.locator("#admin-view")).to_contain_text("Configuration")
            assert not admin_errors,admin_errors
            admin.close()
            # Re-login to exercise paid generator and actual batch request.
            paid=browser.new_context(viewport={"width":1280,"height":800})
            pp=paid.new_page(); paid_errors=[]
            pp.on("pageerror",lambda e:paid_errors.append(str(e)))
            resp=paid.request.post(BASE+"/api/account/login",data={"email":"browser@example.com","password":"browser-password-123"})
            assert resp.ok,resp.text()
            pp.goto(BASE)
            expect(pp.locator("#batch-open")).to_be_visible()
            pp.locator("#pick-voice").click()
            expect(pp.locator(".voice-choice")).to_have_count(2)
            pp.locator(".voice-choice").first.click()
            pp.locator("#batch-open").click()
            pp.locator("#batch-scripts textarea").fill("First batch narration")
            pp.locator("#batch-add").click()
            pp.locator("#batch-scripts textarea").nth(1).fill("Second batch narration")
            pp.locator("#batch-submit").click()
            expect(pp.locator("#batch-dialog")).to_be_hidden()
            expect(pp.locator("#history-list")).to_contain_text("Queued",ignore_case=True)
            assert not paid_errors,paid_errors
            paid.close()
        with patch("edge_tts.run.shutil.disk_usage",return_value=shutil._ntuple_diskusage(20*1024**3,0,20*1024**3)):
            serve(app,run)

def anonymous(browser):
    with tempfile.TemporaryDirectory() as tmp:
        app=create_app(Path(tmp),public_origin=BASE,catalog=Catalog(),start_worker=False,account_mode=False)
        def run():
            page=browser.new_page()
            errors=[]
            page.on("pageerror",lambda e:errors.append(str(e)))
            page.goto(BASE)
            expect(page.locator("#connection")).to_have_text("Connected")
            expect(page.locator("#script")).to_be_visible()
            expect(page.locator("#registered-nav")).to_be_hidden()
            expect(page.locator("#batch-open")).to_be_hidden()
            assert not errors,errors
            page.close()
        serve(app,run)

if __name__=="__main__":
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True,args=["--no-sandbox"])
        try:
            registered(browser)
            anonymous(browser)
        finally:browser.close()
    print("CHROMIUM_SMOKE=PASS")
