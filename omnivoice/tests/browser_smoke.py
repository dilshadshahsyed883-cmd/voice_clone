"""Local browser acceptance. No real GPU, Drive, or VPS calls."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.request
from playwright.sync_api import sync_playwright, expect

def main():
    with tempfile.TemporaryDirectory() as temp:
        url = "http://localhost:18877"
        env = dict(os.environ, VOICE_CLONE_ROOT=str(Path(temp)/"data"),
                   OMNIVOICE_SALAD_KEY_FILE=str(Path(temp)/"salad"),
                   OMNIVOICE_API_TOKEN_FILE=str(Path(temp)/"token"),
                   OMNI_WEB_USER="browserowner", OMNI_WEB_PASSWORD="browser-test-password-123",
                   OMNI_WEB_ORIGIN=url, VOICE_CLONE_WORKER_URL="")
        app_dir = Path(__file__).resolve().parents[1]
        server = subprocess.Popen([sys.executable,"-m","uvicorn","app:app","--host","127.0.0.1","--port","18877"],cwd=app_dir,env=env)
        try:
            for _ in range(80):
                if server.poll() is not None:
                    raise RuntimeError("Local app exited")
                try:
                    with urllib.request.urlopen(url+"/healthz",timeout=1) as r:
                        if r.status == 200: break
                except OSError:
                    time.sleep(.25)
            else: raise RuntimeError("Local app did not become ready")
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page(viewport={"width":1280,"height":900})
                errors=[]
                page.on("pageerror",lambda error:errors.append(str(error)))
                page.goto(url)
                expect(page).to_have_url(url+"/login")
                page.locator("#user").fill("browserowner")
                page.locator("#password").fill("browser-test-password-123")
                page.locator("#submit").click()
                expect(page).to_have_url(url+"/")
                expect(page.locator("#production")).to_be_visible()
                expect(page.locator("#lang")).to_have_value("en")
                page.locator("#script").fill("Test narration")
                expect(page.locator("#count")).to_contain_text("14 /")
                page.locator("#tab-voices").click()
                expect(page.locator("#voices")).to_be_visible()
                expect(page.locator("#clone-lang")).to_have_value("en")
                assert page.locator(".clone-fields #name").count() == 1
                assert page.locator(".clone-fields #clone-lang").count() == 1
                assert page.locator(".clone-upload #consent").count() == 1
                expect(page.locator("#transcribe-reference")).to_be_visible()
                expect(page.locator("#design-name")).to_have_count(0)
                expect(page.locator("#production")).to_be_hidden()
                page.locator("#tab-gpu").click()
                expect(page.locator("#gpu-config")).to_be_visible()
                expect(page.locator("#endpoint")).to_be_hidden()
                expect(page.locator("#salad-org")).to_be_hidden()
                page.locator("#open-connection").click()
                expect(page.locator("#connection-dialog")).to_be_visible()
                expect(page.locator("#endpoint")).to_be_visible()
                page.locator("#cancel-connection").click()
                expect(page.locator("#connection-dialog")).to_be_hidden()
                page.locator("#open-lifecycle").click()
                expect(page.locator("#lifecycle-dialog")).to_be_visible()
                expect(page.locator("#salad-org")).to_be_visible()
                expect(page.locator("#salad-image")).to_have_count(0)
                expect(page.locator("#gpu-image-version")).to_be_visible()
                expect(page.locator("#threshold")).to_have_value("8")
                page.locator('[data-step="threshold:1"]').click()
                expect(page.locator("#threshold")).to_have_value("9")
                expect(page.locator("#timer")).to_have_value("20")
                page.locator("#cancel-lifecycle").click()
                expect(page.locator("#lifecycle-dialog")).to_be_hidden()
                expect(page.locator("#gpu-start")).to_be_visible()
                expect(page.locator("#gpu-image-version")).to_be_hidden()
                expect(page.locator("#key-status")).to_have_count(0)
                page.locator("#worker-choice").select_option("chatterbox")
                expect(page.locator("#cb-open-connection")).to_be_visible()
                expect(page.locator("#cb-endpoint")).to_be_hidden()
                page.locator("#cb-open-connection").click()
                expect(page.locator("#cb-endpoint")).to_be_visible()
                page.locator("#cb-endpoint").fill("https://chatterbox.salad.cloud")
                page.locator("#cb-save-connection").click()
                expect(page.locator("#cb-connection-message")).to_have_text("Saved.")
                page.locator("#cb-cancel-connection").click()
                page.locator("#cb-open-lifecycle").click()
                expect(page.locator("#cb-org")).to_be_visible()
                page.locator("#cb-org").fill("org")
                page.locator("#cb-project").fill("proj")
                page.locator("#cb-group").fill("chatterbox")
                page.locator("#cb-save-lifecycle").click()
                expect(page.locator("#cb-lifecycle-message")).to_have_text("Saved.")
                page.locator("#cb-cancel-lifecycle").click()
                expect(page.locator("#cb-lifecycle-status")).to_have_text("Saved")
                expect(page.locator("#cb-start")).to_be_disabled()
                page.locator("#worker-choice").select_option("omnivoice")
                expect(page.locator("#open-connection")).to_be_visible()
                page.locator("#tab-production").click()
                expect(page.locator("#browse-drive")).to_have_count(0)
                expect(page.locator("#groq-open")).to_be_visible()
                expect(page.locator("#groq-key")).to_be_hidden()
                page.locator("#groq-open").click()
                expect(page.locator("#groq-key")).to_be_visible()
                page.locator("#groq-close").click()
                page.locator("#pick-voice").click()
                expect(page.locator("#voice-dialog")).to_be_visible()
                page.locator("#close-voices").click()
                page.locator("#batch-open").click()
                expect(page.locator("#batch-dialog")).to_be_visible()
                page.locator("#batch-close").click()
                assert page.locator(".voice-controls-dropdown").get_attribute("open") is None
                page.locator("#history-tab").click()
                expect(page.locator("#jobs")).to_be_visible()
                page.locator("#settings-tab").click()
                page.locator("#theme").click()
                assert page.locator("html").get_attribute("data-theme") == "dark"
                page.locator("#theme").click()
                page.set_viewport_size({"width":390,"height":844})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "Mobile layout overflows"
                page.locator("#logout").click()
                expect(page).to_have_url(url+"/login")
                assert not errors, errors
                browser.close()
        finally:
            server.terminate()
            server.wait(timeout=10)

if __name__ == "__main__":
    main()
