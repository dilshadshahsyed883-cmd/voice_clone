"""Release configuration gates, using disposable paths and no host credentials."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from edge_tts.store import Store

DEPLOY=Path(__file__).resolve().parents[1]/"deploy"
def load(name):
    spec=importlib.util.spec_from_file_location(name,DEPLOY/(name+".py"))
    mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod);return mod
env=load("check-env")
ready=load("release-ready")

class ReleaseGateTests(unittest.TestCase):
    def test_modes_and_tls(self):
        base=dict(env.EXPECTED)
        self.assertEqual(env.validate(base),"anonymous")
        with self.assertRaises(SystemExit):env.validate({**base,"EDGE_TTS_ACCOUNT_MODE":"typo"})
        with self.assertRaises(SystemExit):env.validate({**base,"EDGE_TTS_ACCOUNT_MODE":"registered"})
        values={**base,"EDGE_TTS_ACCOUNT_MODE":"registered",**{k:"test" for k in env.SMTP},"EDGE_TTS_SMTP_PORT":"587"}
        self.assertEqual(env.validate(values),"registered")
        with self.assertRaises(SystemExit):env.validate({**values,"EDGE_TTS_SMTP_PORT":"25"})
        with self.assertRaises(SystemExit):env.parse("EDGE_TTS_SMTP_PASSWORD='secret'\n")
        with self.assertRaises(SystemExit):env.parse("FOO=one\nFOO=two\n")

    def test_exact_sha_approval(self):
        sha="a"*40
        text="APPROVED_SHA="+sha+"\n"+"\n".join(k+"=yes" for k in ("COMMERCIAL_PROVIDER_AUTHORIZED","SMTP_DELIVERY_VERIFIED","POLICIES_APPROVED","HTTPS_STAGING_VERIFIED","MAINTENANCE_GATE_VERIFIED","ROLLBACK_PLAN_APPROVED"))
        env.check_approval(text,sha)
        with self.assertRaises(SystemExit):env.check_approval(text,"b"*40)
        with self.assertRaises(SystemExit):env.check_approval(text.replace("POLICIES_APPROVED=yes","POLICIES_APPROVED=no"),sha)

    def test_schema_mode_separation(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            Store(root,account_mode=False)
            ready.offline(temp,"anonymous")
            ready.offline(temp,"registered")
            Store(root,account_mode=True)
            ready.offline(temp,"registered")
            with self.assertRaises(SystemExit):ready.offline(temp,"anonymous")
