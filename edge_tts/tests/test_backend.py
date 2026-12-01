import tempfile, unittest, uuid, shutil, sqlite3, time, asyncio, threading, io, zipfile
from unittest.mock import patch
from pathlib import Path
from fastapi.testclient import TestClient
from edge_tts.run import create_app, render_profile, job_reservation, JOB_RESERVE, DATA_LIMIT, MIN_FREE
from edge_tts.core import split_script, PRODUCTION_CHUNK
from edge_tts.engine import work_signature
from edge_tts.store import Store, LEGACY_OWNER, AUDIO_TTL_SECONDS, Capacity, MAX_ACTIVE, MAX_ACTIVE_PER_OWNER
from edge_tts.sessions import Sessions, COOKIE_NAME, SESSION_AGE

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
        self.client=TestClient(self.app,base_url="https://testserver")
        self.client.__enter__()
        self.client.get("/api/session").raise_for_status()
        self.owner=Sessions(self.app.state.store.session_key).owner(self.client.cookies.get(COOKIE_NAME))
        self.assertIsNotNone(self.owner)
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
        self.assertEqual(self.client.post("/api/jobs",content="x"*1048577,headers={"Content-Type":"application/json"}).status_code,413)
        self.assertEqual(self.client.put("/api/preferences",content="x"*262145,headers={"Content-Type":"application/json"}).status_code,413)
    def test_script_limit(self):
        _, jid=self.submit("x"*60000)
        self.assertEqual(len(self.client.get("/api/jobs/"+jid).json()["script"]),60000)
        body={"script":"x"*60001,"voice_id":"ur-PK-UzmaNeural","request_id":str(uuid.uuid4())}
        self.assertEqual(self.client.post("/api/jobs",json=body).status_code,422)
        self.assertIn('maxlength="60000"',self.client.get("/").text)

    def test_voice_controls_collapsed_markup(self):
        html=self.client.get("/").text
        start=html.index('<details class="voice-controls-dropdown">')
        end=html.index('</details>',start)
        dropdown=html[start:end]
        self.assertIn('<summary><span>Voice Controls</span>',dropdown)
        for id in ("reset-controls","rate","pitch","volume","rate-value","pitch-value","volume-value"):
            self.assertEqual(html.count('id="'+id+'"'),1)
            self.assertIn('id="'+id+'"',dropdown)
        css=self.client.get("/static/style.css").text
        self.assertIn('.voice-controls-dropdown:not([open])>.voice-controls{display:none}',css)

    def test_support_link(self):
        html=self.client.get("/").text
        self.assertIn('class="support-card"',html)
        self.assertIn('WhatsApp Support',html)
        self.assertIn('+92 344 2277804',html)
        self.assertEqual(html.count('href="https://wa.me/923442277804"'),2)
        self.assertEqual(html.count('rel="noopener noreferrer"'),2)
        css=self.client.get("/static/style.css").text
        self.assertIn('#25D366',css)
        self.assertIn('.mobile-support',css)

    def test_queue_and_idempotency(self):
        body,id=self.submit()
        self.assertEqual(self.client.post("/api/jobs",json=body).json()["id"],id)
        self.assertEqual(self.client.post("/api/jobs",json={**body,"script":"Other"}).status_code,409)
        self.assertNotIn("script",self.client.get("/api/jobs").json()["items"][0])
        self.assertEqual(self.client.get("/api/jobs/"+id).json()["script"],"Hello")
        store=self.app.state.store
        self.assertEqual(store.claim()["id"],id)
        store.fail(id,"test")
        self.assertEqual(self.client.post("/api/jobs/"+id+"/retry").status_code,202)
        store.claim();store.recover()
        self.assertEqual(store.get(id,owner=self.owner)["status"],"queued")
    def test_rename_and_delete_active_jobs(self):
        _,jid=self.submit("first")
        _,queued=self.submit("second")
        store=self.app.state.store
        self.assertEqual(self.client.patch("/api/jobs/"+queued,json={"title":"Queued title"}).status_code,204)
        self.assertEqual(store.claim()["id"],jid)
        self.assertEqual(self.client.patch("/api/jobs/"+jid,json={"title":"Generating title"}).status_code,204)
        store.finish(jid,1)
        self.assertEqual(store.get(jid,owner=self.owner)["title"],"Generating title")
        self.assertEqual(self.client.delete("/api/jobs/"+queued).status_code,204)
        self.assertEqual(self.client.get("/api/jobs/"+queued).status_code,404)
        self.assertIsNone(store.claim())
        _,active=self.submit("cancel")
        store.claim()
        self.assertEqual(self.client.delete("/api/jobs/"+active).status_code,204)
        self.assertEqual(self.client.get("/api/jobs/"+active).status_code,404)
        self.assertEqual(store.active_count(),0)

    def test_live_worker_cancellation_drains_before_next_owner(self):
        # Fake renderer waits through cancellation to simulate FFmpeg draining.
        entered=threading.Event(); cancelled=threading.Event(); release=threading.Event(); next_entered=threading.Event()
        observed=[]
        async def renderer(**kw):
            jid=kw["job_id"]
            observed.append(jid)
            path=kw["output_dir"]/(jid+".mp3")
            work=kw["cache_dir"]/(jid+"-fake");work.mkdir()
            (work/"chunk").write_bytes(b"chunk")
            if len(observed)==1:
                entered.set()
                try: await asyncio.sleep(60)
                except asyncio.CancelledError:
                    cancelled.set()
                    while not release.is_set(): await asyncio.sleep(.01)
                    path.write_bytes(b"late partial")
                    raise
            next_entered.set()
            path.write_bytes(b"audio")
            return path
        with tempfile.TemporaryDirectory() as temp, patch("edge_tts.run.verify_mp3",return_value=1000):
            root=Path(temp)
            app=create_app(root,catalog=Catalog(),renderer=renderer)
            with TestClient(app,base_url="https://testserver") as a:
                b=TestClient(app,base_url="https://testserver")
                try:
                    for client in (a,b): client.get("/api/session").raise_for_status()
                    def add(client,label):
                        return client.post("/api/jobs",json={"script":label,"voice_id":"ur-PK-UzmaNeural","request_id":str(uuid.uuid4())}).json()["id"]
                    first=add(a,"first")
                    self.assertTrue(entered.wait(5))
                    second=add(a,"second")
                    other=add(b,"other")
                    self.assertEqual(b.delete("/api/jobs/"+first).status_code,404)
                    self.assertEqual(a.patch("/api/jobs/"+first,json={"title":"Renamed"}).status_code,204)
                    self.assertEqual(a.delete("/api/jobs/"+first).status_code,204)
                    self.assertTrue(cancelled.wait(5))
                    self.assertEqual(a.get("/api/jobs/"+first).status_code,404)
                    self.assertIsNone(app.state.store.claim())
                    self.assertFalse(next_entered.is_set())
                    self.assertTrue((root/"cache"/(first+"-fake")).exists())
                    release.set()
                    self.assertTrue(next_entered.wait(5))
                    deadline=time.monotonic()+5
                    while len(observed)<3 and time.monotonic()<deadline: time.sleep(.02)
                    self.assertEqual(observed,[first,other,second])
                    self.assertFalse((root/"cache"/(first+"-fake")).exists())
                    self.assertFalse((root/"audio"/(first+".mp3")).exists())
                finally:
                    release.set()
                    b.close()

    def test_completed_download_share_delete(self):
        _,id=self.submit()
        store=self.app.state.store;store.claim();store.finish(id,1)
        audio=self.root/"audio"/(id+".mp3");audio.write_bytes(b"0123456789")
        self.assertEqual(self.client.get("/api/jobs/"+id+"/audio",headers={"Range":"bytes=0-2"}).status_code,206)
        self.assertEqual(self.client.patch("/api/jobs/"+id,json={"title":"New"}).status_code,204)
        self.assertEqual(self.client.get("/api/jobs/"+id+"/download").headers["content-disposition"], 'attachment; filename="New.mp3"')
        url=self.client.post("/api/jobs/"+id+"/share").json()["url"]
        path="/s/"+url.rsplit("/",1)[-1]
        self.assertEqual(self.client.get(path).status_code,200)
        self.assertEqual(self.client.delete("/api/jobs/"+id+"/share").status_code,204)
        self.assertEqual(self.client.get(path).status_code,404)
        result=self.client.post("/api/jobs/bulk-download",json={"ids":[id]})
        self.assertEqual(result.status_code,200)
        with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
            self.assertEqual(archive.namelist(),["New.mp3"])
            self.assertEqual(archive.read("New.mp3"),b"0123456789")
        self.assertEqual(self.client.delete("/api/jobs/"+id).status_code,204)
        self.assertFalse(audio.exists())
        self.assertEqual(self.client.get("/api/jobs/"+id).status_code,404)
    def test_download_duplicate_titles(self):
        ids=[]
        store=self.app.state.store
        for title,content in (("cok",b"first"),("cok",b"second"),("COK",b"third")):
            _,jid=self.submit(title)
            self.assertEqual(store.claim()["id"],jid)
            store.finish(jid,1)
            (self.root/"audio"/(jid+".mp3")).write_bytes(content)
            self.assertEqual(self.client.patch("/api/jobs/"+jid,json={"title":title}).status_code,204)
            ids.append(jid)
        result=self.client.post("/api/jobs/bulk-download",json={"ids":ids})
        self.assertEqual(result.status_code,200)
        with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
            self.assertEqual(archive.namelist(),["cok.mp3","cok (1).mp3","COK (2).mp3"])
            self.assertEqual([archive.read(n) for n in archive.namelist()],[b"first",b"second",b"third"])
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
        self.assertEqual({k:Store(self.root).preferences(owner=self.owner)[k] for k in settings},settings)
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
                dst.execute("UPDATE jobs SET status='completed',share_token='legacy-share'")
                dst.execute("DROP INDEX job_owner")
                for column in ("rate","pitch","volume","owner_id"):
                    dst.execute("ALTER TABLE jobs DROP COLUMN "+column)
                dst.execute("DROP TABLE session_signing")
                dst.execute("DROP TABLE workspace_preferences")
                dst.execute("PRAGMA user_version=1")
                dst.commit()
            migrated=Store(root)
            old=migrated.get(jid,owner=LEGACY_OWNER)
            self.assertEqual(old["script"],"Hello")
            self.assertEqual([old[k] for k in ("rate","pitch","volume")],[0,0,0])
            self.assertIsNone(old["share_token"])
            self.assertEqual(migrated.list(1,20,owner=self.owner)["items"],[])

    def test_two_browser_isolation_and_intentional_share(self):
        # The second client uses the same ASGI app and a different cookie jar.
        b=TestClient(self.app,base_url="https://testserver")
        try:
            self.assertEqual(b.get("/api/jobs").status_code,401)
            self.assertEqual(b.get("/api/preferences").status_code,401)
            issued=b.get("/api/session")
            cookie=issued.headers["set-cookie"].lower()
            for flag in ("__host-edge_session=","secure","httponly","samesite=lax","path=/","max-age=31536000"):
                self.assertIn(flag,cookie)
            self.assertNotIn("domain=",cookie)
            self.assertNotEqual(b.cookies.get(COOKIE_NAME),self.client.cookies.get(COOKIE_NAME))
            self.assertEqual(b.get("/api/session").headers.get("set-cookie"),None)
            body,jid=self.submit("private A")
            self.client.put("/api/preferences",json={"rate":20,"favorites":["ur-PK-UzmaNeural"]}).raise_for_status()
            self.assertEqual(b.get("/api/preferences").json()["rate"],0)
            b.put("/api/preferences",json={"pitch":15}).raise_for_status()
            self.assertEqual(self.client.get("/api/preferences").json()["pitch"],0)
            self.assertEqual(b.get("/api/jobs").json()["items"],[])
            self.assertEqual(b.post("/api/jobs",json=body).status_code,202)
            bid=b.get("/api/jobs").json()["items"][0]["id"]
            self.assertNotEqual(jid,bid)
            store=self.app.state.store
            with store.tx() as db:
                db.execute("UPDATE jobs SET status='completed' WHERE id=?",(jid,))
            audio=self.root/"audio"/(jid+".mp3");audio.write_bytes(b"test audio")
            for path in ("","/audio","/download"):
                self.assertEqual(b.get("/api/jobs/"+jid+path).status_code,404)
            for method,path,payload in (("PATCH","",{"title":"stolen"}),("DELETE","",None),("POST","/retry",None),("POST","/share",None),("DELETE","/share",None)):
                response=b.request(method,"/api/jobs/"+jid+path,**({"json":payload} if payload else {}))
                self.assertEqual(response.status_code,404,response.text)
            self.assertEqual(b.post("/api/jobs/bulk-download",json={"ids":[jid]}).status_code,404)
            self.assertEqual(b.post("/api/jobs/bulk-delete",json={"ids":[jid,bid]}).status_code,404)
            self.assertTrue(audio.is_file())
            share=self.client.post("/api/jobs/"+jid+"/share").json()["url"].rsplit("/",1)[-1]
            self.assertEqual(b.get("/s/"+share).status_code,200)
            self.client.delete("/api/jobs/"+jid+"/share").raise_for_status()
            self.assertEqual(b.get("/s/"+share).status_code,404)
            self.assertNotIn("owner_id",self.client.get("/api/jobs/"+jid).json())
            # Signing key and valid owner survive process/database reopening.
            self.assertEqual(Sessions(Store(self.root).session_key).owner(self.client.cookies.get(COOKIE_NAME)),self.owner)
        finally:
            b.close()

    def test_session_expiry_and_tampering(self):
        signer=Sessions(self.app.state.store.session_key)
        token=signer.issue(now=1000)
        self.assertIsNotNone(signer.owner(token,now=1000))
        self.assertIsNone(signer.owner(token,now=1000+SESSION_AGE))
        tampered=token[:-1]+("0" if token[-1]!="0" else "1")
        self.assertIsNone(signer.owner(tampered,now=1000))
        valid=signer.issue()
        bad=valid[:-1]+("0" if valid[-1]!="0" else "1")
        other=TestClient(self.app,base_url="https://testserver")
        try:
            for value in (bad,token):
                self.assertEqual(other.get("/api/jobs",headers={"Cookie":COOKIE_NAME+"="+value}).status_code,401)
                self.assertEqual(other.get("/api/preferences",headers={"Cookie":COOKIE_NAME+"="+value}).status_code,401)
        finally:
            other.close()

    def test_five_hour_retention_and_share_revocation(self):
        _,jid=self.submit("expires")
        _,queued=self.submit("queued")
        store=self.app.state.store
        self.assertEqual(store.claim()["id"],jid)
        with patch("edge_tts.store.time.time",return_value=100000):
            store.finish(jid,1)
        job=store.get(jid,owner=self.owner)
        self.assertEqual(job["expires_at"],100000+5*3600)
        self.assertEqual(AUDIO_TTL_SECONDS,18000)
        audio=self.root/"audio"/(jid+".mp3");audio.write_bytes(b"test audio")
        cache=self.root/"cache"/(jid+"-test");cache.mkdir();(cache/"chunk").write_bytes(b"cache")
        # Use a current expiry for API tests, then advance to the exact deadline.
        with store.tx() as db:
            db.execute("UPDATE jobs SET expires_at=? WHERE id=?",(int(time.time())+18000,jid))
        deadline=store.get(jid,owner=self.owner)["expires_at"]
        self.assertEqual(store.expire_completed(deadline-1),[])
        share=self.client.post("/api/jobs/"+jid+"/share").json()["url"].rsplit("/",1)[-1]
        self.assertEqual(self.client.patch("/api/jobs/"+jid,json={"title":"Renamed"}).status_code,204)
        self.assertEqual(store.get(jid,owner=self.owner)["expires_at"],deadline)
        self.assertEqual(self.client.get("/s/"+share).status_code,200)
        with store.tx() as db:
            db.execute("UPDATE jobs SET expires_at=? WHERE id=?",(int(time.time())-1,jid))
            db.execute("UPDATE jobs SET expires_at=? WHERE id=?",(int(time.time())-1,queued))
        self.assertEqual(self.client.get("/s/"+share).status_code,404)
        self.assertEqual(self.client.get("/api/jobs/"+jid+"/audio").status_code,404)
        self.assertFalse(audio.exists());self.assertFalse(cache.exists())
        items=self.client.get("/api/jobs").json()["items"]
        self.assertEqual([j["id"] for j in items],[queued])
        self.assertEqual(store.get(queued,owner=self.owner)["status"],"queued")
        self.assertEqual(self.client.get("/api/preferences").status_code,200)

    def test_retention_startup_cleanup(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);store=Store(root)
            signer=Sessions(store.session_key);owner=signer.owner(signer.issue())
            job=store.submit(str(uuid.uuid4()),"old",{"id":"ur-PK-UzmaNeural","name":"Uzma"},owner=owner)
            jid=job["id"];store.claim();store.finish(jid,1)
            with store.tx() as db:
                db.execute("UPDATE jobs SET expires_at=1 WHERE id=?",(jid,))
            (root/"audio").mkdir();audio=root/"audio"/(jid+".mp3");audio.write_bytes(b"expired")
            with TestClient(create_app(root,catalog=Catalog(),start_worker=False),base_url="https://testserver") as client:
                self.assertFalse(audio.exists())
                self.assertIn(jid,Store(root).tombstones())
                self.assertEqual(client.get("/healthz").status_code,200)

    def test_round_robin_fairness_10_and_3(self):
        store=self.app.state.store
        voice={"id":"ur-PK-UzmaNeural","name":"Uzma"}
        a=self.owner
        signer=Sessions(store.session_key)
        c=signer.owner(signer.issue())
        def submit(owner,label):
            return store.submit(str(uuid.uuid4()),label,voice,owner=owner)["id"]
        a_ids=[submit(a,"A"+str(i)) for i in range(10)]
        first=store.claim()
        self.assertEqual(first["id"],a_ids[0])
        # A cannot claim another job, even if another caller tries.
        self.assertIsNone(store.claim())
        c_ids=[submit(c,"C"+str(i)) for i in range(3)]
        store.finish(first["id"],1)
        expected=[c_ids[0],a_ids[1],c_ids[1],a_ids[2],c_ids[2]]+a_ids[3:]
        actual=[]
        for index in range(len(expected)):
            # Persist queue fairness across Store reopening.
            store=Store(self.root)
            job=store.claim()
            actual.append(job["id"])
            self.assertIsNone(store.claim())
            if index==2: store.fail(job["id"],"test failure")
            else: store.finish(job["id"],1)
        self.assertEqual(actual,expected)
        self.assertIsNone(store.claim())

    def test_round_robin_new_user_and_restart(self):
        store=self.app.state.store
        voice={"id":"ur-PK-UzmaNeural","name":"Uzma"}
        signer=Sessions(store.session_key)
        a,b,c=[signer.owner(signer.issue()) for _ in range(3)]
        def add(owner):
            return store.submit(str(uuid.uuid4()),"test",voice,owner=owner)["id"]
        a1,a2=add(a),add(a)
        self.assertEqual(store.claim()["id"],a1)
        b1,b2=add(b),add(b)
        c1=add(c)
        store.finish(a1,1)
        self.assertEqual(store.claim()["id"],b1)
        # Crash while B is active; recovery gives existing waiting owners turns first.
        store=Store(self.root);store.recover()
        for jid in (c1,a2,b1,b2):
            job=store.claim()
            self.assertEqual(job["id"],jid)
            store.finish(jid,1)
        self.assertIsNone(store.claim())

    def test_global_and_per_owner_queue_limits(self):
        self.assertEqual(MAX_ACTIVE,50)
        self.assertEqual(MAX_ACTIVE_PER_OWNER,10)
        store=self.app.state.store
        voice={"id":"ur-PK-UzmaNeural","name":"Uzma"}
        signer=Sessions(store.session_key)
        owners=[signer.owner(signer.issue()) for _ in range(6)]
        def add(owner):
            return store.submit(str(uuid.uuid4()),"queue",voice,owner=owner)["id"]
        first=add(owners[0])
        self.assertEqual(store.claim()["id"],first)
        for _ in range(9): add(owners[0])
        with self.assertRaisesRegex(Capacity,"Your queue"):
            add(owners[0])
        store.fail(first,"test")
        add(owners[0])
        with self.assertRaisesRegex(Capacity,"Your queue"):
            store.retry(first,owner=owners[0])
        for owner in owners[1:5]:
            for _ in range(10): add(owner)
        self.assertEqual(store.active_count(),50)
        with self.assertRaisesRegex(Capacity,"Global queue"):
            add(owners[5])
        job=store.claim()
        store.finish(job["id"],1)
        add(owners[5])
        self.assertEqual(store.active_count(),50)

    def test_storage_budget(self):
        self.assertEqual(DATA_LIMIT, 8*1024**3)
        self.assertEqual(MIN_FREE, 512*1024**2)

    def test_production_speed_profile_and_legacy_cache(self):
        script="Alpha. "*2800
        _,id=self.submit(script)
        job=self.app.state.store.get(id,owner=self.owner)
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
        self.assertEqual(Store(self.root).preferences(owner=self.owner),{**payload,"rate":0,"pitch":0,"volume":0})
        # Use database capacity independently of host free space.
        from unittest.mock import patch
        with patch("edge_tts.store.MAX_ACTIVE",1):
            self.submit()
            r=self.client.post("/api/jobs",json={"script":"Other","voice_id":"ur-PK-UzmaNeural","request_id":str(uuid.uuid4())})
            self.assertEqual(r.status_code,429)
