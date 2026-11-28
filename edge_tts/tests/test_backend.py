import tempfile, unittest, uuid, shutil, sqlite3, time
from unittest.mock import patch
from pathlib import Path
from fastapi.testclient import TestClient
from edge_tts.run import create_app, render_profile, job_reservation, JOB_RESERVE, DATA_LIMIT, MIN_FREE
from edge_tts.core import split_script, PRODUCTION_CHUNK
from edge_tts.engine import work_signature
from edge_tts.store import Store

class Catalog:
    async def list(self):
        return [{"id":"ur-PK-UzmaNeural","name":"Uzma","locale":"ur-PK","language":"Urdu","country":"Pakistan","gender":"Female"}]
    async def require(self,id):
        for v in await self.list():
            if v["id"]==id: return v
        raise ValueError("unknown")

class BackendTests(unittest.TestCase):
    def setUp(self):
        self.disk=patch('edge_tts.run.shutil.disk_usage',return_value=shutil._ntuple_diskusage(20*1024**3,0,20*1024**3))
        self.disk.start();self.addCleanup(self.disk.stop)
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.app=create_app(self.root,catalog=Catalog(),start_worker=False)
        self.client=TestClient(self.app)
        self.client.__enter__()
    def tearDown(self):
        self.client.__exit__(None,None,None);self.temp.cleanup()
    def submit(self,script="Hello"):
        body={"script":script,"voice_id":"ur-PK-UzmaNeural","request_id":str(uuid.uuid4())}
        r=self.client.post("/api/jobs",json=body);self.assertEqual(r.status_code,202,r.text)
        return body,r.json()["id"]
    def test_routes_and_origin(self):
        self.assertEqual(self.client.get("/healthz").json(),{"ok":True,"service":"edge-tts-web"})
        self.assertEqual(self.client.get("/").status_code,200)
        self.assertEqual(self.client.get("/static/app.js").status_code,200)
        self.assertEqual(self.client.get("/api/voices").json()["voices"][0]["language"],"Urdu")
        self.assertEqual(self.client.put("/api/preferences",json={},headers={"Origin":"https://wrong.example"}).status_code,403)
        self.assertEqual(self.client.put("/api/preferences",json={},headers={"Host":"edge.scenebuilder.online"}).status_code,403)
        self.assertEqual(self.client.post("/api/jobs",content="x"*262145,headers={"Content-Type":"application/json"}).status_code,413)
    def test_queue_and_idempotency(self):
        body,id=self.submit()
        self.assertEqual(self.client.post("/api/jobs",json=body).json()["id"],id)
        self.assertEqual(self.client.post("/api/jobs",json={**body,"script":"Other"}).status_code,409)
        self.assertEqual(self.client.delete("/api/jobs/"+id).status_code,409)
        self.assertNotIn("script",self.client.get("/api/jobs").json()["items"][0])
        self.assertEqual(self.client.get("/api/jobs/"+id).json()["script"],"Hello")
        store=self.app.state.store
        self.assertEqual(store.claim()["id"],id)
        store.fail(id,"test")
        self.assertEqual(self.client.post("/api/jobs/"+id+"/retry").status_code,202)
        store.claim();store.recover()
        self.assertEqual(store.get(id)["status"],"queued")
    def test_completed_download_share_delete(self):
        _,id=self.submit()
        store=self.app.state.store;store.claim();store.finish(id,1)
        audio=self.root/"audio"/(id+".mp3");audio.write_bytes(b"0123456789")
        self.assertEqual(self.client.get("/api/jobs/"+id+"/audio",headers={"Range":"bytes=0-2"}).status_code,206)
        self.assertEqual(self.client.patch("/api/jobs/"+id,json={"title":"New"}).status_code,204)
        self.assertIn("New",self.client.get("/api/jobs/"+id+"/download").headers["content-disposition"])
        url=self.client.post("/api/jobs/"+id+"/share").json()["url"]
        path="/s/"+url.rsplit("/",1)[-1]
        self.assertEqual(self.client.get(path).status_code,200)
        self.assertEqual(self.client.delete("/api/jobs/"+id+"/share").status_code,204)
        self.assertEqual(self.client.get(path).status_code,404)
        self.assertEqual(self.client.post("/api/jobs/bulk-download",json={"ids":[id]}).status_code,200)
        self.assertEqual(self.client.delete("/api/jobs/"+id).status_code,204)
        self.assertFalse(audio.exists())
        self.assertEqual(self.client.get("/api/jobs/"+id).status_code,404)
    def test_native_controls_snapshot_retry_preferences(self):
        settings={"rate":20,"pitch":-15,"volume":10}
        body={"script":"Native controls","voice_id":"ur-PK-UzmaNeural","request_id":str(uuid.uuid4()),**settings}
        r=self.client.post("/api/jobs",json=body)
        self.assertEqual(r.status_code,202,r.text)
        jid=r.json()["id"]
        self.assertEqual(self.client.post("/api/jobs",json=body).json()["id"],jid)
        self.assertEqual(self.client.post("/api/jobs",json={**body,"rate":0}).status_code,409)
        for key,value in (("rate",51),("pitch",-101),("volume",51),("rate",1.5)):
            self.assertEqual(self.client.post("/api/jobs",json={**body,key:value}).status_code,422)
        self.assertEqual(self.client.put("/api/preferences",json=settings).status_code,200)
        self.assertEqual({k:Store(self.root).preferences()[k] for k in settings},settings)
        store=self.app.state.store;store.claim();store.fail(jid,"retry")
        self.assertEqual(self.client.post("/api/jobs/"+jid+"/retry").status_code,202)
        job=store.claim()
        self.assertEqual({k:job[k] for k in settings},settings)
        detail=self.client.get("/api/jobs/"+jid).json()
        self.assertEqual({k:detail[k] for k in settings},settings)
        self.assertEqual(self.client.get("/api/voices/ur-PK-UzmaNeural/preview?pitch=101").status_code,422)

    def test_additive_migration_preserves_legacy_jobs(self):
        _,jid=self.submit()
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            with sqlite3.connect(self.app.state.store.path) as src, sqlite3.connect(root/"jobs.sqlite3") as dst:
                src.backup(dst)
                for column in ("rate","pitch","volume"):
                    dst.execute("ALTER TABLE jobs DROP COLUMN "+column)
                dst.commit()
            migrated=Store(root).get(jid)
            self.assertEqual(migrated["script"],"Hello")
            self.assertEqual([migrated[k] for k in ("rate","pitch","volume")],[0,0,0])

    def test_storage_budget(self):
        self.assertEqual(DATA_LIMIT, 8*1024**3)
        self.assertEqual(MIN_FREE, 512*1024**2)

    def test_production_speed_profile_and_legacy_cache(self):
        script="Alpha. "*2800
        _,id=self.submit(script)
        job=self.app.state.store.get(id)
        self.assertEqual(job["total_chunks"],len(split_script(script,1500)))
        self.assertEqual(render_profile(job,self.root/"cache"),(1500,15))
        legacy=self.root/"cache"/(id+"-"+work_signature(script.strip(),job["voice_id"],0,0,0,2600))
        legacy.mkdir(parents=True)
        self.assertEqual(render_profile(job,self.root/"cache"),(2600,10))
        self.assertGreaterEqual(job_reservation(script.strip()),JOB_RESERVE)
        self.assertGreaterEqual(job_reservation(script.strip()),len(split_script(script,1500))*8*1024**2)

    def test_preferences_and_capacity(self):
        payload={"voice_id":"ur-PK-UzmaNeural","favorites":["ur-PK-UzmaNeural"],"filters":{"gender":"Female","language":"Urdu","country":"Pakistan"},"only_favorites":True}
        self.assertEqual(self.client.put("/api/preferences",json=payload).status_code,200)
        self.assertEqual(Store(self.root).preferences(),{**payload,"rate":0,"pitch":0,"volume":0})
        # Use database capacity independently of host free space.
        from unittest.mock import patch
        with patch("edge_tts.store.MAX_ACTIVE",1):
            self.submit()
            r=self.client.post("/api/jobs",json={"script":"Other","voice_id":"ur-PK-UzmaNeural","request_id":str(uuid.uuid4())})
            self.assertEqual(r.status_code,429)
