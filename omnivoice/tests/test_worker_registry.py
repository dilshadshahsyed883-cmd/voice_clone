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
                self.assertEqual(result["active_engine"], "omnivoice")
                self.assertEqual(wr.get_workers()["selected_config"], "chatterbox")
                self.assertFalse(result["chatterbox"]["production_ready"])
                self.assertNotIn("token-test", json.dumps(result))
                self.assertEqual(os.stat(wr.secret_path()).st_mode & 0o777, 0o600)
                wr.save_chatterbox(wr.ChatterboxConfig(**{**data, "salad_api_key":"", "api_token":""}))
                self.assertEqual(wr.secrets()["api_token"], "token-test")
                wr.select_worker(wr.WorkerSelection(worker="omnivoice"))
                self.assertEqual(wr.get_workers()["chatterbox"]["group"], "cb")
                wr.patch_chatterbox(wr.ChatterboxPatch(timer=25))
                self.assertEqual(wr.get_workers()["chatterbox"]["timer"], 25)
                self.assertEqual(wr.get_workers()["chatterbox"]["endpoint_url"], "https://cb.salad.cloud")
                self.assertEqual(wr.secrets()["api_token"], "token-test")
                with self.assertRaises(HTTPException):
                    wr.save_chatterbox(wr.ChatterboxConfig(**{**data, "endpoint_url":"https://omni.salad.cloud"}))
                with self.assertRaises(HTTPException):
                    wr.save_chatterbox(wr.ChatterboxConfig(**{**data, "group":"omni"}))
                self.assertEqual(wr.get_workers()["chatterbox"]["group"], "cb")
