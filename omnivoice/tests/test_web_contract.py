import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

class WebContract(unittest.TestCase):
    def test_private_web_and_omni_only_routes(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {
                "VOICE_CLONE_ROOT": str(Path(temp) / "data"),
                "OMNIVOICE_SALAD_KEY_FILE": str(Path(temp) / "salad"),
                "OMNIVOICE_API_TOKEN_FILE": str(Path(temp) / "token"),
                "OMNI_WEB_USER": "testowner",
                "OMNI_WEB_PASSWORD": "test-password-not-production",
                "OMNI_WEB_ORIGIN": "https://omni.scenebuilder.online",
                "VOICE_CLONE_WORKER_URL": "",
            }):
                import app as web
                auth = ("testowner", "test-password-not-production")
                headers = {"Origin": "https://omni.scenebuilder.online", "X-Omni-Request": "1"}
                with TestClient(web.app) as client:
                    self.assertEqual(client.get("/healthz").status_code, 200)
                    self.assertEqual(client.get("/").status_code, 401)
                    page = client.get("/", auth=auth)
                    self.assertEqual(page.status_code, 200)
                    for tab in ("Production", "Voice Profiles", "GPU Config"):
                        self.assertIn(tab, page.text)
                    self.assertEqual(client.get("/tts/api/clone/profiles", auth=auth).json()["profiles"], [])
                    self.assertEqual(client.get("/tts/api/clone/worker/config", auth=auth).status_code, 404)
                    payload = {"profile_id": "CLV-TEST0000", "text": "test", "language": "hi", "engine": "chatterbox"}
                    self.assertEqual(client.post("/tts/api/clone/generate", auth=auth, json=payload).status_code, 403)
                    with patch.object(web.vc, "queue_clone", return_value={"ok": True}) as queue:
                        self.assertEqual(client.post("/tts/api/clone/generate", auth=auth, headers=headers, json=payload).status_code, 200)
                        self.assertEqual(queue.call_args.args[0].engine, "omnivoice")
                        payload["language"] = "en"
                        self.assertEqual(client.post("/tts/api/clone/generate", auth=auth, headers=headers, json=payload).status_code, 400)
                    self.assertFalse(Path(temp, "salad").exists())

if __name__ == "__main__":
    unittest.main()
