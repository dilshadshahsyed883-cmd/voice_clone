import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException


class WorkerRegistryTests(unittest.TestCase):
    def test_persistent_selection_and_isolated_credentials(self):
        import worker_registry as wr
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            root.mkdir(exist_ok=True)
            with patch.object(wr.vc, "ROOT", root), patch.object(wr.vc, "DB_PATH", root / "test.db"), patch.object(wr.vc, "effective_omnivoice_config", return_value={"endpoint_url": "https://omni.salad.cloud"}), patch("salad_lifecycle.settings", return_value={"organization": "org", "project": "proj", "group": "omni"}):
                self.assertEqual(wr.get_workers()["selected_config"], "omnivoice")
                wr.select_worker(wr.WorkerSelection(worker="chatterbox"))
                data = {"endpoint_url":"https://cb.salad.cloud", "organization":"org", "project":"proj", "group":"cb", "salad_api_key":"key-test", "api_token":"token-test"}
                result = wr.save_chatterbox(wr.ChatterboxConfig(**data))
                self.assertEqual(result["active_engine"], "chatterbox")
                self.assertEqual(wr.get_workers()["selected_config"], "chatterbox")
                self.assertTrue(result["chatterbox"]["production_ready"])
                self.assertNotIn("token-test", json.dumps(result))
                self.assertEqual(os.stat(wr.secret_path()).st_mode & 0o777, 0o600)
                wr.save_chatterbox(wr.ChatterboxConfig(**{**data, "salad_api_key":"", "api_token":""}))
                self.assertEqual(wr.secrets()["api_token"], "token-test")
                wr.select_worker(wr.WorkerSelection(worker="omnivoice"))
                self.assertEqual(wr.get_workers()["chatterbox"]["group"], "cb")
                self.assertEqual(wr.get_workers()["chatterbox"]["idle_timeout"], 60)
                wr.patch_chatterbox(wr.ChatterboxPatch(timer=25,idle_timeout=180))
                self.assertEqual(wr.get_workers()["chatterbox"]["idle_timeout"], 180)
                self.assertEqual(wr.get_workers()["chatterbox"]["timer"], 25)
                self.assertEqual(wr.get_workers()["chatterbox"]["endpoint_url"], "https://cb.salad.cloud")
                self.assertEqual(wr.secrets()["api_token"], "token-test")
                with self.assertRaises(HTTPException):
                    wr.save_chatterbox(wr.ChatterboxConfig(**{**data, "endpoint_url":"https://omni.salad.cloud"}))
                with self.assertRaises(HTTPException):
                    wr.save_chatterbox(wr.ChatterboxConfig(**{**data, "group":"omni"}))
                self.assertEqual(wr.get_workers()["chatterbox"]["group"], "cb")


class SingleWorkerGuardTests(unittest.TestCase):
    def test_omni_start_requires_stopped_peer_and_selection(self):
        import worker_registry as wr
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.object(wr.vc, "ROOT", root), patch.object(wr.vc, "DB_PATH", root / "guard.db"):
                with wr.vc.db() as con:
                    wr.migrate(con)
                    wr.require_peer_stopped(con, "omnivoice")
                    con.execute("UPDATE voice_worker_view SET worker='chatterbox' WHERE id=1")
                    with self.assertRaises(ValueError):
                        wr.require_peer_stopped(con, "omnivoice")
                    con.execute("UPDATE voice_worker_view SET worker='omnivoice' WHERE id=1")
                    cb = {"endpoint_url":"https://cb.salad.cloud","organization":"org","project":"proj","group":"cb"}
                    con.execute("INSERT INTO voice_worker_staged VALUES('chatterbox',?)", (json.dumps(cb),))
                    with self.assertRaises(ValueError):
                        wr.require_peer_stopped(con, "omnivoice")
                    group = {"replicas":1,"autostart_policy":False,"networking":{"dns":"cb.salad.cloud","auth":True},"current_state":{"status":"running"}}
                    with patch.object(wr, "secrets", return_value={"salad_api_key":"test"}), patch("salad_lifecycle.get", return_value=group):
                        with self.assertRaises(ValueError):
                            wr.require_peer_stopped(con, "omnivoice")
                        group["current_state"]["status"] = "stopped"
                        wr.require_peer_stopped(con, "omnivoice")
                        group["autostart_policy"] = True
                        with self.assertRaises(ValueError):
                            wr.require_peer_stopped(con, "omnivoice")


class QualificationStartTests(unittest.TestCase):
    def test_journal_blocks_duplicate_and_peer_start(self):
        import worker_registry as wr
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.object(wr.vc,"ROOT",root), patch.object(wr.vc,"DB_PATH",root/"qual.db"):
                with wr.vc.db() as con:
                    wr.migrate(con)
                    con.execute("UPDATE voice_worker_view SET worker='chatterbox' WHERE id=1")
                binding=("/group",{},"stopped",{}, {})
                with patch.object(wr,"require_peer_stopped"), patch.object(wr,"cb_binding",return_value=binding), patch("salad_lifecycle.post") as post:
                    wr.chatterbox_start()
                    post.assert_called_once()
                    with self.assertRaises(HTTPException):
                        wr.chatterbox_start()
                    post.assert_called_once()
                with wr.vc.db() as con:
                    con.execute("UPDATE voice_worker_view SET worker='omnivoice' WHERE id=1")
                    with self.assertRaises(ValueError):
                        wr.require_peer_stopped(con,"omnivoice")
                with patch.object(wr,"cb_binding",return_value=("/group",{},"running",{},{})), patch("salad_lifecycle.post") as post:
                    wr.cb_status()
                    wr.chatterbox_stop()
                    post.assert_called_once()
                with patch.object(wr,"cb_binding",return_value=binding):
                    wr.cb_status()
                with wr.vc.db() as con:
                    self.assertEqual(wr.cb_journal(con),{})


class OperatorManagedImageTests(unittest.TestCase):
    def test_chatterbox_accepts_rotated_image_and_checks_gateway(self):
        import worker_registry as wr
        config = {"organization":"org","project":"proj","group":"cb","endpoint_url":"https://cb.salad.cloud","exclusive":True}
        group = {"replicas":1,"autostart_policy":False,"networking":{"dns":"cb.salad.cloud","auth":True},"current_state":{"status":"stopped"},"container":{"image":"ghcr.io/example/chatterbox:v2"}}
        with patch.object(wr,"public",return_value={"chatterbox":config}), patch.object(wr,"secrets",return_value={"salad_api_key":"key","api_token":"token"}), patch("salad_lifecycle.get",return_value=group):
            self.assertEqual(wr.cb_binding(None)[2],"stopped")
            group["container"]["image"]="ghcr.io/example/chatterbox:v3"
            self.assertEqual(wr.cb_binding(None)[2],"stopped")
            group["networking"]["dns"]="wrong.salad.cloud"
            with self.assertRaisesRegex(ValueError,"endpoint"):
                wr.cb_binding(None)


class ChatterboxAdapterTests(unittest.TestCase):
    def test_chunks_limit_and_preserve_text(self):
        from voice_clone_dispatcher import _chatterbox_chunks
        text=" ".join(["A short sentence for narration."]*100)
        chunks=_chatterbox_chunks(text)
        self.assertTrue(all(0<len(c)<=350 for c in chunks))
        self.assertEqual(" ".join(chunks),text)


class ChatterboxLifecycleTests(unittest.TestCase):
    def test_idle_stop_and_pending_job_barrier(self):
        import worker_registry as wr
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            with patch.object(wr.vc,"ROOT",root), patch.object(wr.vc,"DB_PATH",root/"life.db"):
                with wr.vc.db() as con:
                    con.execute("CREATE TABLE jobs(engine TEXT,status TEXT)")
                    wr.cb_save_journal(con,{"path":"/group","observed_active":True,"idle_since":1})
                    con.execute("INSERT INTO jobs VALUES('chatterbox','waiting_worker')")
                binding=("/group",{},"running",{"idle_timeout":180}, {})
                with patch.object(wr,"cb_binding",return_value=binding), patch.object(wr,"cb_status",return_value={"state":"ready"}), patch.object(wr,"cb_stop") as stop, patch.object(wr.time,"time",return_value=200):
                    wr.qualification_tick()
                    stop.assert_not_called()
                    with wr.vc.db() as con:
                        con.execute("DELETE FROM jobs")
                        j=wr.cb_journal(con)
                        j["idle_since"]=100
                        wr.cb_save_journal(con,j)
                    wr.qualification_tick()
                    stop.assert_not_called()
                    with wr.vc.db() as con:
                        j=wr.cb_journal(con)
                        j["idle_since"]=1
                        wr.cb_save_journal(con,j)
                    wr.qualification_tick()
                    stop.assert_called_once()


class ExternalWorkerAdoptionTests(unittest.TestCase):
    def test_adopt_verified_running_worker_without_restart(self):
        import worker_registry as wr
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            with patch.object(wr.vc,"ROOT",root), patch.object(wr.vc,"DB_PATH",root/"adopt.db"):
                wr.select_worker(wr.WorkerSelection(worker="chatterbox"))
                config={"endpoint_url":"https://cb.salad.cloud"}
                keys={"salad_api_key":"key","api_token":"token"}
                binding=("/group",{},"running",config,keys)
                with patch.object(wr,"cb_binding",return_value=binding), patch.object(wr,"require_peer_stopped") as peer, patch.object(wr,"cb_ready",return_value=True), patch.object(wr,"cb_token_verified",return_value=False) as auth, patch("salad_lifecycle.post") as post:
                    self.assertNotEqual(wr.cb_status()["state"],"ready")
                    with wr.vc.db() as con:
                        self.assertFalse(wr.cb_journal(con))
                    auth.return_value=True
                    peer.side_effect=ValueError("OmniVoice must be stopped")
                    self.assertNotEqual(wr.cb_status()["state"],"ready")
                    peer.side_effect=None
                    status=wr.cb_status()
                    self.assertEqual(status["state"],"ready")
                    self.assertTrue(status["stop_allowed"])
                    with wr.vc.db() as con:
                        self.assertTrue(wr.cb_journal(con)["adopted"])
                    self.assertEqual(wr.cb_dispatch_binding()[0],config["endpoint_url"])
                    peer.side_effect=ValueError("OmniVoice must be stopped")
                    self.assertIsNone(wr.cb_dispatch_binding())
                    post.assert_not_called()


class ChatterboxVariantReadinessTests(unittest.TestCase):
    def test_accepts_turbo_and_flash_only_when_ready(self):
        import worker_registry as wr
        from unittest.mock import Mock
        cb={"endpoint_url":"https://example.salad.cloud"}
        keys={"salad_api_key":"key","api_token":"token"}
        response=Mock(status_code=200)
        with patch.object(wr.requests,"get",return_value=response):
            for variant, engine, ready, expected in [
                ("turbo","chatterbox",True,True),
                ("flash","chatterbox",True,True),
                ("flash","chatterbox",False,False),
                ("other","chatterbox",True,False),
                ("flash","omnivoice",True,False),
            ]:
                response.json.return_value={"engine":engine,"variant":variant,"ready":ready}
                self.assertEqual(wr.cb_ready(cb,keys),expected)
            response.status_code=503
            response.json.return_value={"engine":"chatterbox","variant":"flash","ready":True}
            self.assertFalse(wr.cb_ready(cb,keys))


class FlashBatchDispatchTests(unittest.TestCase):
    def test_capability_and_legacy_fallback(self):
        import voice_clone_dispatcher as d
        from unittest.mock import Mock
        response=Mock(status_code=200)
        with patch.object(d.requests,"get",return_value=response):
            for data,expected in [
                ({"engine":"chatterbox","variant":"turbo","ready":True},1),
                ({"engine":"chatterbox","variant":"flash","ready":True},1),
                ({"engine":"chatterbox","variant":"flash","ready":True,"batch_api":1,"batch_size":4},4),
                ({"engine":"chatterbox","variant":"flash","ready":True,"batch_api":1,"batch_size":99},1),
                ({"engine":"chatterbox","variant":"flash","ready":False,"batch_api":1,"batch_size":2},1)]:
                response.json.return_value=data
                self.assertEqual(d._chatterbox_batch_size("https://worker",{}),expected)

    def test_batch_submission_order_and_legacy(self):
        import io,wave
        import voice_clone_dispatcher as d
        from unittest.mock import Mock
        chunks=["First.","Second.","Third."]
        buf=io.BytesIO()
        with wave.open(buf,"wb") as a:
            a.setnchannels(1);a.setsampwidth(2);a.setframerate(24000);a.writeframes(b"\x01\x00"*2400)
        audio=Mock(status_code=200,content=buf.getvalue())
        status=Mock(status_code=200);status.json.return_value={"state":"completed"}
        posted=Mock(status_code=202);posted.json.return_value={"job_id":"a"*32}
        for size,expected in [(2,[{"texts":["First.","Second."]},{"text":"Third."}]),(1,[{"text":c} for c in chunks])]:
            with tempfile.TemporaryDirectory() as td:
                ref=Path(td)/"ref.wav";ref.write_bytes(b"test")
                with patch.object(d,"_chatterbox_chunks",return_value=chunks),patch.object(d,"_chatterbox_batch_size",return_value=size),patch.object(d.requests,"post",return_value=posted) as post,patch.object(d.requests,"get",side_effect=[status,audio]*len(expected)):
                    result,ext=d._chatterbox_audio(("https://worker",{}),{"text":"test","speed":1},ref)
                    self.assertEqual(ext,"wav")
                    self.assertEqual(post.call_count,len(expected))
                    for call,payload in zip(post.call_args_list,expected):
                        self.assertEqual(call.args[0],"https://worker"+("/v1/batches" if "texts" in payload else "/v1/jobs"))
                        self.assertTrue(all(call.kwargs["json"][k]==v for k,v in payload.items()))
                    with wave.open(io.BytesIO(result),"rb") as a:
                        self.assertEqual(a.getnframes(),2400*len(expected))


class RuntimeInferenceSettingsTests(unittest.TestCase):
    def test_save_persists_without_touching_worker_credentials(self):
        import worker_registry as wr
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            with patch.object(wr.vc,"ROOT",root),patch.object(wr.vc,"DB_PATH",root/"test.db"):
                self.assertEqual(wr.get_inference()["batch_size"],2)
                wr.save_inference(wr.InferenceSettings(backend="flashinfer",batch_size=4))
                self.assertEqual(wr.get_workers()["chatterbox"]["inference"],{"backend":"flashinfer","batch_size":4})
                self.assertFalse(wr.secret_path().exists())
    def test_runtime_backend_and_size_snapshot(self):
        import voice_clone_dispatcher as d
        from unittest.mock import Mock
        import io,wave
        buf=io.BytesIO()
        with wave.open(buf,"wb") as a:
            a.setnchannels(1);a.setsampwidth(2);a.setframerate(24000);a.writeframes(b"\x01\x00"*2400)
        ready=Mock(status_code=200);ready.json.return_value={"engine":"chatterbox","variant":"flash","ready":True,"inference_api":1}
        status=Mock(status_code=200);status.json.return_value={"state":"completed","metrics":{"inference_s":0.1,"peak_vram_mib":500}}
        audio=Mock(status_code=200,content=buf.getvalue())
        posted=Mock(status_code=202);posted.json.return_value={"job_id":"a"*32}
        with tempfile.TemporaryDirectory() as td:
            ref=Path(td)/"ref.wav";ref.write_bytes(b"test")
            job={"text":"test","settings_json":json.dumps({"flash_backend":"flashinfer","flash_batch_size":4})}
            with patch.object(d,"_chatterbox_chunks",return_value=["one","two","three","four"]),patch.object(d.requests,"post",return_value=posted) as post,patch.object(d.requests,"get",side_effect=[ready,status,audio]):
                d._chatterbox_audio(("https://worker",{}),job,ref)
                self.assertEqual(post.call_args.kwargs["json"]["backend"],"flashinfer")
                self.assertEqual(len(post.call_args.kwargs["json"]["texts"]),4)
                self.assertEqual(job["flash_report"]["peak_vram_mib"],500)
