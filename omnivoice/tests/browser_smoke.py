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
                page.locator("#script").fill("Test narration")
                expect(page.locator("#count")).to_contain_text("14 /")
                page.locator("#tab-voices").click()
                expect(page.locator("#voices")).to_be_visible()
                expect(page.locator("#production")).to_be_hidden()
                page.locator("#tab-gpu").click()
                expect(page.locator("#gpu-config")).to_be_visible()
                page.locator("#tab-production").click()
                page.route("**/tts/api/clone/drive-folders", lambda route:route.fulfill(json={"ok":True,"folders":["Narration"]}))
                page.locator("#browse-drive").click()
                expect(page.locator("#drive-folders option")).to_have_count(1)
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
