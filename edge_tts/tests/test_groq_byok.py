import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from edge_tts.groq_byok import Groq
from edge_tts.store import Store

KEY="gsk_"+"a"*48
VOICE={"id":"en-US-AndrewNeural","name":"Andrew"}

class GroqTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.out=self.root/"audio"
        self.out.mkdir()
        self.store=Store(self.root)
        self.groq=Groq(self.store,self.root,self.out)

    def save(self,owner="a"):
        with patch("httpx.AsyncClient.get",new=AsyncMock(return_value=httpx.Response(200))):
            asyncio.run(self.groq.save(owner,KEY))

    def job(self,owner,rid):
        return self.store.submit(rid,"Narration",VOICE,owner=owner)["id"]

    def test_isolation_and_encryption(self):
        self.save()
        self.assertEqual(self.groq.status("a"),{"configured":True})
        self.assertEqual(self.groq.status("b"),{"configured":False})
        with self.store.tx() as db:
            encrypted=db.execute("SELECT encrypted FROM groq_keys").fetchone()[0]
        self.assertNotIn(KEY.encode(),encrypted)
        self.assertEqual(self.groq.cipher.decrypt(encrypted),KEY.encode())
        self.assertEqual(os.stat(self.root/"groq-encryption.key").st_mode&0o777,0o600)
        a=self.job("a","a"); b=self.job("b","b")
        self.assertEqual(self.groq.job_state(a),"pending")
        self.assertEqual(self.groq.job_state(b),"disabled")
        self.assertIsNone(self.groq.claim())
        self.store.claim();self.store.finish(a,1)
        self.assertEqual(self.groq.claim()["job_id"],a)
        data=json.dumps({"words":[],"segments":[]}).encode()
        self.groq.finish(a,data)
        self.assertEqual((self.out/(a+".json")).read_bytes(),data)
        self.assertEqual(self.groq.job_state(a),"completed")
        self.groq.remove("a")
        self.assertFalse(self.groq.status("a")["configured"])
        self.assertEqual(self.groq.job_state(self.job("a","next")),"disabled")

    def test_removal_during_request_discards_response(self):
        self.save()
        a=self.job("a","a")
        self.store.claim();self.store.finish(a,1)
        self.assertEqual(self.groq.claim()["job_id"],a)
        self.groq.remove("a")
        self.groq.finish(a,b'{}')
        self.assertFalse((self.out/(a+".json")).exists())
        self.assertEqual(self.groq.job_state(a),"failed")

    def test_server_key_never_used_as_fallback(self):
        with patch.dict(os.environ,{"GROQ_API_KEY":KEY}):
            a=self.job("a","a")
            self.assertEqual(self.groq.job_state(a),"disabled")
            self.store.claim();self.store.finish(a,1)
            self.assertIsNone(self.groq.claim())

    def test_restart_does_not_repeat_uncertain_billable_request(self):
        self.save()
        a=self.job("a","a")
        self.store.claim();self.store.finish(a,1)
        self.assertEqual(self.groq.claim()["job_id"],a)
        restored=Groq(self.store,self.root,self.out)
        self.assertEqual(restored.job_state(a),"failed")
        self.assertIsNone(restored.claim())
        self.assertTrue(restored.status("a")["configured"])
