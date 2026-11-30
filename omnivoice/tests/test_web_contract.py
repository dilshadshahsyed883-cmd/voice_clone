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
                    with web.vc.db() as con:
                        con.execute("INSERT INTO profiles(profile_id,name,source_filename,sample_file,sample_sha256,duration_seconds,created_at,owner_username,engine_pref) VALUES('CLV-TEST0000','Test','test.wav','test.wav','sha',3,'now','testowner','omnivoice')")
                        con.execute("INSERT INTO jobs(job_id,profile_id,text,text_file,created_at,owner_username,engine,status) VALUES('CLJ-TEST0000','CLV-TEST0000','text','sample.txt','now','testowner','omnivoice','waiting_worker')")
                    from voice_clone_dispatcher import _claim_job
                    path = "/tts/api/clone/jobs/CLJ-TEST0000/"
                    def action(name):
                        return client.post(path + name, auth=auth, headers=headers)
                    self.assertEqual(action("pause").status_code, 200)
                    self.assertIsNone(_claim_job(False, True))
                    self.assertEqual(action("resume").status_code, 200)
                    self.assertEqual(action("cancel").status_code, 200)
                    self.assertIsNone(_claim_job(False, True))
                    self.assertEqual(action("retry").status_code, 200)
                    self.assertEqual(_claim_job(False, True)["job_id"], "CLJ-TEST0000")
                    self.assertEqual(action("cancel").status_code, 409)
                    self.assertEqual(action("retry").status_code, 409)
                    self.assertFalse(Path(temp, "salad").exists())
                    from salad_lifecycle import tick
                    from unittest.mock import Mock
                    with web.vc.db() as con:
                        con.execute("UPDATE jobs SET status='waiting_worker' WHERE job_id='CLJ-TEST0000'")
                    image = "ghcr.io/example/omnivoice@sha256:" + "a"*64
                    env = {"OMNI_SALAD_AUTO_START":"1", "OMNI_SALAD_DEDICATED":"1",
                           "OMNI_SALAD_ORGANIZATION":"org", "OMNI_SALAD_PROJECT":"project",
                           "OMNI_SALAD_CONTAINER_GROUP":"omni", "OMNI_SALAD_IMAGE":image}
                    group = Mock(status_code=200)
                    group.json.return_value = {"replicas":1, "autostart_policy":False,
                        "container":{"image":image}, "current_state":{"status":"stopped"}}
                    with patch.dict(os.environ, env), patch("salad_lifecycle.effective_omnivoice_config", return_value={"endpoint_url":"https://example.salad.cloud"}), patch("salad_lifecycle._read_secret", return_value="test"), patch("salad_lifecycle.requests.get", return_value=group), patch("salad_lifecycle.requests.post", return_value=Mock(status_code=202)) as post:
                        with patch("salad_lifecycle.LAST_POLL", 0):
                            tick()
                        with patch("salad_lifecycle.LAST_POLL", 0):
                            tick()
                        self.assertEqual(post.call_count, 1)

if __name__ == "__main__":
    unittest.main()
