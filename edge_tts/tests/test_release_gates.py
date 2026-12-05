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
        values={**base,"EDGE_TTS_ACCOUNT_MODE":"registered",**{k:"test" for k in env.SMTP},"EDGE_TTS_SMTP_PORT":"587","EDGE_TTS_GOOGLE_CLIENT_ID":"1234567890-example.apps.googleusercontent.com"}
        self.assertEqual(env.validate(values),"registered")
        with self.assertRaises(SystemExit):env.validate({**values,"EDGE_TTS_GOOGLE_CLIENT_ID":"invalid"})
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


class ExactMainCIGateTests(unittest.TestCase):
    def test_rejects_untrusted_or_wrong_commit_runs(self):
        import importlib.util
        from pathlib import Path
        path=Path(__file__).resolve().parents[1]/"deploy"/"verify-ci.py"
        spec=importlib.util.spec_from_file_location("release_verify_ci",path)
        verifier=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(verifier)
        sha="a"*40
        repository="dilshadshahsyed883-cmd/voice_clone"
        for workflow in ["edge-tts-source-tests.yml"]:
            run={"head_sha":sha,"head_branch":"main","event":"push","status":"completed",
                 "conclusion":"success","path":".github/workflows/"+workflow,
                 "repository":{"full_name":repository},"head_repository":{"full_name":repository}}
            def verify(payload):
                return verifier.verified(payload,sha)
            self.assertTrue(verify({"workflow_runs":[run]}))
            self.assertFalse(verify({"workflow_runs":[]}))
            for field, value in (("head_sha","b"*40),("event","pull_request"),
                                 ("status","in_progress"),("conclusion","failure"),
                                 ("head_branch","feature"),("path","other.yml"),
                                 ("head_repository",{"full_name":"other/repo"})):
                self.assertFalse(verify({"workflow_runs":[dict(run,**{field:value})]}),field)

