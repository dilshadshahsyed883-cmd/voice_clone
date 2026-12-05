"""Google Identity Services login regressions using mocked, verified ID-token claims."""
import os
from google.auth.transport import requests as google_requests
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from edge_tts.accounts import COOKIE, provision_admin
from edge_tts.run import create_app

class GoogleSignInTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.mail=[]
        self.app=create_app(Path(self.tmp.name),start_worker=False,account_mode=True,
                            account_mailer=lambda *args:self.mail.append(args))
        self.client=TestClient(self.app,base_url="https://testserver")
        self.client.__enter__()
        self.addCleanup(self.client.__exit__,None,None,None)

    def google_login(self,email="google@example.com",subject="google-subject-123",name="Google User"):
        with patch.dict(os.environ,{"EDGE_TTS_GOOGLE_CLIENT_ID":"test-client-id"}):
            config=self.client.get("/api/account/google/config")
            self.assertEqual(config.status_code,200,config.text)
            self.assertTrue(config.json()["enabled"])
            claims={"aud":"test-client-id","iss":"https://accounts.google.com","sub":subject,
                    "email":email,"email_verified":True,"name":name,"nonce":config.json()["nonce"]}
            with patch.object(google_requests,"Request",return_value=object()), patch("google.oauth2.id_token.verify_oauth2_token",return_value=claims):
                response=self.client.post("/api/account/google",json={"credential":"x"*128})
        return response

    def test_google_first_login_creates_verified_free_account_and_session(self):
        response=self.google_login()
        self.assertEqual(response.status_code,200,response.text)
        self.assertTrue(response.json()["ok"])
        cookie=next(value for value in response.headers.get_list("set-cookie") if value.startswith(COOKIE+"="))
        self.assertIn("HttpOnly",cookie)
        self.assertIn("Secure",cookie)
        self.assertIn("SameSite=lax",cookie)
        me=self.client.get("/api/account/me")
        self.assertEqual(me.status_code,200,me.text)
        self.assertEqual(me.json()["email"],"google@example.com")
        self.assertTrue(me.json()["verified"])
        self.assertEqual(me.json()["plan"],"FREE")
        with self.app.state.store.tx() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM account_identities WHERE provider='google'").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT count(*) FROM account_subscriptions").fetchone()[0],1)

    def test_google_links_existing_verified_email_account(self):
        self.client.post("/api/account/register",json={"name":"Existing","email":"google@example.com","password":"sample-passphrase-123"})
        token=self.mail[-1][-1]
        self.client.post("/api/account/verification/confirm",json={"token":token})
        before=self.client.post("/api/account/login",json={"email":"google@example.com","password":"sample-passphrase-123"})
        self.assertEqual(before.status_code,200)
        original=self.client.get("/api/account/me").json()["id"]
        self.client.post("/api/account/logout",json={})
        response=self.google_login()
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.client.get("/api/account/me").json()["id"],original)

    def test_google_nonce_is_one_time_and_invalid_token_is_rejected(self):
        with patch.dict(os.environ,{"EDGE_TTS_GOOGLE_CLIENT_ID":"test-client-id"}):
            config=self.client.get("/api/account/google/config")
            nonce=config.json()["nonce"]
            with patch.object(google_requests,"Request",return_value=object()), patch("google.oauth2.id_token.verify_oauth2_token",return_value={
                "aud":"test-client-id","iss":"https://accounts.google.com","sub":"sub","email":"bad@example.com",
                "email_verified":True,"name":"Bad","nonce":"wrong"}):
                bad=self.client.post("/api/account/google",json={"credential":"x"*128})
            self.assertEqual(bad.status_code,401)
            with patch.object(google_requests,"Request",return_value=object()), patch("google.oauth2.id_token.verify_oauth2_token",return_value={
                "aud":"test-client-id","iss":"https://accounts.google.com","sub":"sub","email":"ok@example.com",
                "email_verified":True,"name":"OK","nonce":nonce}):
                good=self.client.post("/api/account/google",json={"credential":"x"*128})
            self.assertEqual(good.status_code,200,good.text)
            replay=self.client.post("/api/account/google",json={"credential":"x"*128})
            self.assertEqual(replay.status_code,401)

    def test_google_signin_does_not_bypass_admin_totp(self):
        self.client.post("/api/account/register",json={"name":"Admin","email":"admin@example.com","password":"sample-passphrase-123"})
        self.client.post("/api/account/verification/confirm",json={"token":self.mail[-1][-1]})
        provision_admin(self.app.state.store,"admin@example.com")
        response=self.google_login(email="admin@example.com",subject="admin-subject")
        self.assertEqual(response.status_code,401,response.text)
        self.assertEqual(self.client.get("/api/account/me").status_code,401)

    def test_google_button_is_disabled_without_client_id(self):
        with patch.dict(os.environ,{"EDGE_TTS_GOOGLE_CLIENT_ID":""}):
            response=self.client.get("/api/account/google/config")
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json(),{"enabled":False})
