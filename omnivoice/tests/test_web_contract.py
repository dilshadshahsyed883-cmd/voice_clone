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
                headers = {"Origin": "https://omni.scenebuilder.online", "X-Omni-Request": "1"}
                with TestClient(web.app, base_url="https://omni.scenebuilder.online") as client:
                    self.assertEqual(client.get("/healthz").status_code, 200)
                    self.assertEqual(client.get("/", follow_redirects=False).status_code, 303)
                    self.assertEqual(client.get("/tts/api/clone/profiles").status_code, 401)
                    self.assertEqual(client.post("/login", json={"username":"testowner","password":"wrong"}).status_code, 403)
                    self.assertEqual(client.post("/login", headers=headers, json={"username":"testowner","password":"wrong"}).status_code, 401)
                    signed = client.post("/login", headers=headers, json={"username":"testowner","password":"test-password-not-production"})
                    self.assertEqual(signed.status_code, 200)
                    self.assertIn("HttpOnly", signed.headers["set-cookie"])
                    self.assertIn("Secure", signed.headers["set-cookie"])
                    page = client.get("/")
                    self.assertEqual(page.status_code, 200)
                    for tab in ("Production", "Voice Profiles", "GPU Config"):
                        self.assertIn(tab, page.text)
                    self.assertEqual(client.get("/tts/api/clone/profiles").json()["profiles"], [])
                    from unittest.mock import Mock
                    self.assertEqual(client.get("/tts/api/clone/drive-folders").status_code, 404)
                    self.assertFalse(client.get("/tts/api/clone/groq").json()["configured"])
                    self.assertEqual(client.post("/tts/api/clone/omnivoice/design/preview",headers=headers,json={}).status_code,404)
                    payload_ref={"audio_base64":"YQ==","source_filename":"ref.wav","language":"en","consent":False}
                    self.assertEqual(client.post("/tts/api/clone/profiles/transcribe",headers=headers,json=payload_ref).status_code,400)
                    payload_ref["consent"]=True
                    self.assertEqual(client.post("/tts/api/clone/profiles/transcribe",headers=headers,json=payload_ref).status_code,409)
                    with patch("groq_local.reference_text",return_value="Reference text"):
                        self.assertEqual(client.post("/tts/api/clone/profiles/transcribe",headers=headers,json=payload_ref).json()["text"],"Reference text")
                    from process_lock import acquire
                    first = acquire(temp, "test-lane")
                    try:
                        with self.assertRaises(RuntimeError):
                            acquire(temp, "test-lane")
                    finally:
                        first.close()
                    self.assertEqual(client.get("/tts/api/clone/worker/config").status_code, 404)
                    payload = {"profile_id": "CLV-TEST0000", "text": "test", "language": "hi", "engine": "chatterbox"}
                    self.assertEqual(client.post("/tts/api/clone/generate", json=payload).status_code, 403)
                    with patch.object(web.vc, "queue_clone", return_value={"ok": True}) as queue:
                        self.assertEqual(client.post("/tts/api/clone/generate", headers=headers, json=payload).status_code, 200)
                        self.assertEqual(queue.call_args.args[0].engine, "omnivoice")
                        self.assertEqual(queue.call_args.args[0].drive_folder, "")
                        payload["language"] = "en"
                        self.assertEqual(client.post("/tts/api/clone/generate", headers=headers, json=payload).status_code, 200)
                        self.assertEqual(queue.call_args.args[0].language, "en")
                        payload["language"] = "auto"
                        self.assertEqual(client.post("/tts/api/clone/generate", headers=headers, json=payload).status_code, 200)
                        self.assertEqual(queue.call_args.args[0].language, "en")
                        payload["language"] = "xx"
                        self.assertEqual(client.post("/tts/api/clone/generate", headers=headers, json=payload).status_code, 400)
                        self.assertEqual(client.post("/tts/api/clone/workers/selection",headers=headers,json={"worker":"chatterbox"}).status_code,200)
                        payload["language"]="en"
                        self.assertEqual(client.post("/tts/api/clone/generate",headers=headers,json=payload).status_code,200)
                        self.assertEqual(queue.call_args.args[0].engine,"chatterbox")
                        payload["language"]="hi"
                        self.assertEqual(client.post("/tts/api/clone/generate",headers=headers,json=payload).status_code,400)
                        self.assertEqual(client.post("/tts/api/clone/workers/selection",headers=headers,json={"worker":"omnivoice"}).status_code,200)
                    with web.vc.db() as con:
                        con.execute("INSERT INTO profiles(profile_id,name,source_filename,sample_file,sample_sha256,duration_seconds,created_at,owner_username,engine_pref) VALUES('CLV-TEST0000','Test','test.wav','test.wav','sha',3,'now','testowner','omnivoice')")
                        con.execute("INSERT INTO jobs(job_id,profile_id,text,text_file,created_at,owner_username,engine,status) VALUES('CLJ-TEST0000','CLV-TEST0000','text','sample.txt','now','testowner','omnivoice','waiting_worker')")
                    from voice_clone_dispatcher import _claim_job
                    path = "/tts/api/clone/jobs/CLJ-TEST0000/"
                    def action(name):
                        return client.post(path + name, headers=headers)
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
                    from unittest.mock import Mock
                    with patch.object(web.vc, "effective_omnivoice_config", return_value={"endpoint_url":"https://example.salad.cloud","ready_path":"/readyz"}), patch.object(web.vc, "omnivoice_auth_headers", return_value={}):
                        with patch.object(web.vc.requests, "get", return_value=Mock(status_code=503)) as get:
                            self.assertFalse(web.vc.omnivoice_worker_health()[0])
                            self.assertTrue(get.call_args.args[0].endswith("/readyz"))
                        with patch.object(web.vc.requests, "get", return_value=Mock(status_code=200, **{"json.return_value":{"ready":False}})):
                            self.assertFalse(web.vc.omnivoice_worker_health()[0])
                        with patch.object(web.vc.requests, "get", return_value=Mock(status_code=200, **{"json.return_value":{"ready":True}})):
                            self.assertTrue(web.vc.omnivoice_worker_health()[0])
                    from salad_lifecycle import tick, manual_start
                    from unittest.mock import Mock
                    with web.vc.db() as con:
                        con.execute("UPDATE jobs SET status='waiting_worker' WHERE job_id='CLJ-TEST0000'")
                    image="ghcr.io/example/omnivoice@sha256:"+"a"*64
                    env={"OMNI_SALAD_DEDICATED":"1","OMNI_SALAD_ORGANIZATION":"org","OMNI_SALAD_PROJECT":"project","OMNI_SALAD_CONTAINER_GROUP":"omni","OMNI_SALAD_IMAGE":image,"OMNI_SALAD_ENDPOINT":"https://example.salad.cloud","OMNI_SALAD_EXCLUSIVE":"1"}
                    group=Mock(status_code=200)
                    group.json.return_value={"replicas":1,"autostart_policy":False,"container":{"image":image},"current_state":{"status":"stopped"}}
                    with patch.dict(os.environ,env),patch("salad_lifecycle.effective_omnivoice_config",return_value={"endpoint_url":"https://example.salad.cloud"}),patch("salad_lifecycle._read_secret",return_value="test"),patch("salad_lifecycle.requests.get",return_value=group),patch("salad_lifecycle.requests.post",return_value=Mock(status_code=202)) as post:
                        with patch("salad_lifecycle.LAST_POLL",0):
                            tick()
                        self.assertEqual(post.call_count,0)
                        manual_start()
                        self.assertEqual(post.call_count,1)
                        with self.assertRaises(ValueError):
                            manual_start()
                        self.assertEqual(post.call_count,1)
                    from salad_lifecycle import record,save
                    group.json.return_value["current_state"]["status"]="running"
                    from datetime import datetime,timezone
                    instance={"id":"12345678-1234-1234-1234-123456789012","machine_id":"12345678-1234-1234-1234-123456789013","version":1,"state":"running","ready":True}
                    def get_state(path,headers):
                        return {"instances":[instance]} if path.endswith("/instances") else instance
                    with patch.dict(os.environ,env),patch("salad_lifecycle.effective_omnivoice_config",return_value={"endpoint_url":"https://example.salad.cloud"}),patch("salad_lifecycle._read_secret",return_value="test"),patch("salad_lifecycle.verified_group",return_value="running"),patch("salad_lifecycle.get",side_effect=get_state),patch("salad_lifecycle.omnivoice_worker_health",return_value=(True,"")),patch("salad_lifecycle.post") as mutation:
                        with patch("salad_lifecycle.LAST_POLL",0):
                            tick()
                        self.assertEqual(mutation.call_count,0)
                        with web.vc.db() as con:
                            r=record(con)
                            r["idle_since"]=1
                            save(con,r)
                        with patch("salad_lifecycle.LAST_POLL",0):
                            tick()
                        self.assertEqual(mutation.call_count,0) # queued job blocks stop
                        with web.vc.db() as con:
                            con.execute("UPDATE jobs SET status='completed' WHERE job_id='CLJ-TEST0000'")
                            r=record(con)
                            r["uncertain"]=True
                            r["idle_since"]=1
                            save(con,r)
                        with patch("salad_lifecycle.LAST_POLL",0):
                            tick()
                        self.assertEqual(mutation.call_count,0)
                        with web.vc.db() as con:
                            r=record(con)
                            r["uncertain"]=False
                            r["idle_since"]=1
                            save(con,r)
                        with patch("salad_lifecycle.LAST_POLL",0):
                            tick()
                        self.assertTrue(mutation.call_args.args[0].endswith("/stop"))
                        with patch("salad_lifecycle.LAST_POLL",0):
                            tick()
                        self.assertEqual(mutation.call_count,1)
                        with web.vc.db() as con:
                            r=record(con)
                            r.pop("intent",None)
                            r.pop("idle_since",None)
                            save(con,r)
                        instance.update(state="downloading",ready=False,pulling_progress=.03,update_time=datetime.fromtimestamp(1,timezone.utc).isoformat())
                        with patch("salad_lifecycle.LAST_POLL",0):
                            tick()
                        self.assertTrue(mutation.call_args.args[0].endswith("/reallocate"))
                        with patch("salad_lifecycle.LAST_POLL",0):
                            tick()
                        self.assertEqual(mutation.call_count,2)
                    key="gsk_"+"a"*40
                    with patch("groq_local.client") as session:
                        session.return_value.__enter__.return_value.get.return_value=Mock(status_code=200)
                        self.assertTrue(client.post("/tts/api/clone/groq",headers=headers,json={"key":key}).json()["configured"])
                    with web.vc.db() as con:
                        encrypted=con.execute("SELECT encrypted FROM omni_groq_keys").fetchone()[0]
                        self.assertNotIn(key.encode(),encrypted)
                        con.execute("INSERT INTO jobs(job_id,profile_id,text,created_at,owner_username,engine,status,output_basename,audio_file) VALUES('CLJ-GROQ000000','CLV-TEST0000','hello','now','testowner','omnivoice','completed','narration','test.wav')")
                    (web.vc.AUDIO_DIR/"test.wav").write_bytes(b"audio")
                    claimed=web.groq.claim()
                    self.assertEqual(claimed["job_id"],"CLJ-GROQ000000")
                    self.assertEqual(web.groq.cipher().decrypt(claimed["encrypted"]).decode(),key)
                    web.groq.finish(claimed["job_id"],b'{"words":[],"segments":[]}')
                    self.assertEqual(client.get("/tts/api/clone/jobs/CLJ-GROQ000000/transcript").status_code,200)
                    self.assertIn("narration.wav",client.get("/tts/api/clone/jobs/CLJ-GROQ000000/download").headers["content-disposition"])
                    zipped=client.post("/tts/api/clone/jobs/bulk-download",headers=headers,json={"ids":["CLJ-GROQ000000"]})
                    import io,zipfile
                    self.assertEqual(set(zipfile.ZipFile(io.BytesIO(zipped.content)).namelist()),{"narration.wav","narration.json"})
                    self.assertEqual(client.post("/tts/api/clone/jobs/bulk-delete",headers=headers,json={"ids":["CLJ-GROQ000000"]}).status_code,200)
                    self.assertFalse((web.vc.AUDIO_DIR/"test.wav").exists())
                    self.assertEqual(client.delete("/tts/api/clone/groq",headers=headers).status_code,200)
                    lifecycle={"organization":"org","project":"project","group":"omni","exclusive":True,"threshold":20,"timer":60}
                    group.json.return_value["current_state"]["status"]="stopped"
                    group.json.return_value["networking"]={"dns":"wrong.salad.cloud","auth":True}
                    with patch("salad_lifecycle.effective_omnivoice_config",return_value={"endpoint_url":"https://example.salad.cloud"}),patch("salad_lifecycle._read_secret",return_value="test"),patch("salad_lifecycle.requests.get",return_value=group),patch("salad_lifecycle.requests.post") as mutations:
                        self.assertEqual(client.post("/tts/api/clone/gpu-lifecycle/config",headers=headers,json=lifecycle).status_code,409)
                        group.json.return_value["networking"]["dns"]="example.salad.cloud"
                        self.assertEqual(client.post("/tts/api/clone/gpu-lifecycle/config",headers=headers,json={**lifecycle,"idle_timeout":240}).status_code,200)
                         self.assertEqual(client.get("/tts/api/clone/gpu-lifecycle").json()["settings"]["idle_timeout"],240)
                        approved="ghcr.io/dilshadshahsyed883-cmd/voice_clone@sha256:b6369a243e1f8bc8e8c43f4c55f6eb7d4399d9b85aaf1ded248c3c4eb78aad22"
                        group.json.return_value["container"]["image"]=approved
                        saved=client.post("/tts/api/clone/gpu-lifecycle/config",headers=headers,json=lifecycle)
                        self.assertEqual(saved.status_code,200,saved.text)
                        self.assertEqual(saved.json()["settings"]["image"],approved)
                        self.assertEqual(saved.json()["image_version"],"Salad container image")
                        group.json.return_value["container"]["image"]="ghcr.io/example/omnivoice:new-tag"
                        self.assertEqual(client.get("/tts/api/clone/gpu-lifecycle").json()["settings"]["image"],"ghcr.io/example/omnivoice:new-tag")
                        self.assertEqual(saved.json()["settings"]["threshold"],20)
                        self.assertEqual(saved.json()["settings"]["timer"],60)
                        self.assertEqual(saved.json()["state"],"stopped")
                        self.assertEqual(client.get("/tts/api/clone/gpu-lifecycle").json()["settings"]["group"],"omni")
                        self.assertEqual(mutations.call_count,0)
                    self.assertEqual(client.post("/logout", headers=headers).status_code, 200)
                    self.assertEqual(client.get("/tts/api/clone/profiles").status_code, 401)
                    for _ in range(web.MAX_FAILURES):
                        self.assertEqual(client.post("/login", headers=headers, json={"username":"testowner","password":"wrong"}).status_code, 401)
                    self.assertEqual(client.post("/login", headers=headers, json={"username":"testowner","password":"wrong"}).status_code, 429)

if __name__ == "__main__":
    unittest.main()
