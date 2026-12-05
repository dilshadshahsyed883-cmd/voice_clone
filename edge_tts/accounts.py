"""Registered account foundation; no payment, commission or quota spending yet."""
from __future__ import annotations
import base64
import hashlib
import hmac
import re
import secrets
import sqlite3
import struct
import threading
import time
import uuid

COOKIE = "__Host-edge_account"
SHORT_AGE = 12 * 3600
LONG_AGE = 30 * 86400
TOKEN_AGE = 3600
EMAIL = re.compile(r"[a-z0-9.!#$%&'*+/=?^_\x60{|}~-]+@[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.[a-z]{2,63}", re.ASCII)
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
FREE_QUOTA = 20000
HASH_SLOTS = threading.BoundedSemaphore(2)

class Invalid(Exception): pass
class Denied(Exception): pass
class Throttled(Exception): pass

def migrate(db):
    # Use individual statements; executescript commits implicitly.
    for statement in (
        """CREATE TABLE IF NOT EXISTS accounts (
        id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
        password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('user','admin')),
        verified_at INTEGER, created_at INTEGER NOT NULL, suspended INTEGER NOT NULL DEFAULT 0 CHECK(suspended IN (0,1)),
        referral_code TEXT NOT NULL UNIQUE, admin_totp TEXT, last_totp_step INTEGER NOT NULL DEFAULT -1)""",
        """CREATE TABLE IF NOT EXISTS account_subscriptions (
        account_id TEXT PRIMARY KEY REFERENCES accounts(id), plan TEXT NOT NULL DEFAULT 'FREE'
        CHECK(plan IN ('FREE','PLUS','PRO')), assigned_at INTEGER NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS account_sessions (
        token_hash TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id),
        created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL)""",
        """CREATE INDEX IF NOT EXISTS account_session_owner ON account_sessions(account_id)""",
        """CREATE TABLE IF NOT EXISTS account_tokens (
        token_hash TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id),
        purpose TEXT NOT NULL CHECK(purpose IN ('verify','reset')), expires_at INTEGER NOT NULL,
        UNIQUE(account_id,purpose))""",
        """CREATE TABLE IF NOT EXISTS account_throttles (
        action TEXT NOT NULL, subject TEXT NOT NULL, window_start INTEGER NOT NULL, attempts INTEGER NOT NULL,
        PRIMARY KEY(action,subject))""",
        """CREATE TABLE IF NOT EXISTS account_audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT, account_id TEXT REFERENCES accounts(id),
        event TEXT NOT NULL, created_at INTEGER NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS account_identities (
        provider TEXT NOT NULL CHECK(provider='google'), subject TEXT NOT NULL,
        account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        created_at INTEGER NOT NULL, PRIMARY KEY(provider,subject), UNIQUE(account_id,provider))""",
        """CREATE TABLE IF NOT EXISTS google_login_nonces (
        nonce_hash TEXT PRIMARY KEY, expires_at INTEGER NOT NULL)""",
    ):
        db.execute(statement)

def stamp():
    return int(time.time())

def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()

def normalize_email(value):
    email = value.strip().lower()
    if len(email)>254 or not EMAIL.fullmatch(email) or ".." in email:
        raise Invalid("Enter a valid email address")
    local, domain = email.rsplit("@",1)
    if len(local)>64 or local.startswith(".") or local.endswith(".") or any(not part or part.startswith("-") or part.endswith("-") for part in domain.split(".")):
        raise Invalid("Enter a valid email address")
    return email

def password_hash(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    if not HASH_SLOTS.acquire(timeout=2):
        raise Throttled("Authentication is busy; try again shortly")
    try:
        result = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=32768, r=8, p=1, maxmem=64*1024*1024, dklen=32)
        return salt.hex()+":"+result.hex()
    finally:
        HASH_SLOTS.release()

def password_matches(password, encoded):
    try:
        salt, _ = encoded.split(":")
        return hmac.compare_digest(password_hash(password, bytes.fromhex(salt)),encoded)
    except (ValueError, TypeError):
        return False

def validate_password(password):
    if not 12 <= len(password) <= 128:
        raise Invalid("Use a password of 12–128 characters")

def audit(db, account_id, event):
    db.execute("INSERT INTO account_audit(account_id,event,created_at) VALUES(?,?,?)",(account_id,event,stamp()))

def public(row):
    return {"id":row["id"],"name":row["name"],"email":row["email"],"role":row["role"],
            "verified":row["verified_at"] is not None,"referral_code":row["referral_code"],
            "plan":row["plan"],"free_monthly_quota":FREE_QUOTA}

class Accounts:
    def __init__(self, store, mailer):
        self.store, self.mailer = store, mailer
        self.dummy_hash = password_hash(secrets.token_urlsafe(32))

    def issue_google_nonce(self):
        nonce=secrets.token_urlsafe(32)
        t=stamp()
        with self.store.tx() as db:
            db.execute("DELETE FROM google_login_nonces WHERE expires_at<=?",(t,))
            db.execute("INSERT INTO google_login_nonces VALUES(?,?)",(digest(nonce),t+600))
        return nonce

    def consume_google_nonce(self, nonce):
        if not isinstance(nonce,str) or not TOKEN.fullmatch(nonce):
            return False
        with self.store.tx() as db:
            row=db.execute("SELECT expires_at FROM google_login_nonces WHERE nonce_hash=?",(digest(nonce),)).fetchone()
            db.execute("DELETE FROM google_login_nonces WHERE nonce_hash=?",(digest(nonce),))
            return bool(row and row["expires_at"]>stamp())

    def google_login(self,email,name,subject,attribution_kind=None,attribution_code=None,utm_source=None,utm_campaign=None):
        email=normalize_email(email)
        subject=subject.strip() if isinstance(subject,str) else ""
        name=" ".join((name or "").split())[:100] or email.split("@",1)[0]
        if not subject or len(subject)>255:
            raise Invalid("Invalid Google account")
        self.throttle("google_login",email,20)
        token=secrets.token_urlsafe(32)
        t=stamp()
        age=SHORT_AGE
        # Google-only accounts receive an unpredictable unusable password hash.
        # A user may later set a password through the normal verified-email reset flow.
        unusable_password=secrets.token_hex(16)+":"+secrets.token_hex(32)
        try:
            with self.store.tx() as db:
                identity=db.execute("""SELECT a.* FROM account_identities i
                    JOIN accounts a ON a.id=i.account_id
                    WHERE i.provider='google' AND i.subject=?""",(subject,)).fetchone()
                if identity:
                    row=identity
                    if row["suspended"] or row["role"]=="admin":
                        raise Denied("This account must use administrator sign-in")
                    if row["email"]!=email:
                        conflict=db.execute("SELECT id FROM accounts WHERE email=?",(email,)).fetchone()
                        if conflict and conflict["id"]!=row["id"]:
                            raise Denied("This Google email is already linked to another account")
                        db.execute("UPDATE accounts SET email=? WHERE id=?",(email,row["id"]))
                        audit(db,row["id"],"google_email_updated")
                    account_id=row["id"]
                else:
                    row=db.execute("SELECT * FROM accounts WHERE email=?",(email,)).fetchone()
                    if row:
                        if row["suspended"] or row["role"]=="admin":
                            raise Denied("This account must use administrator sign-in")
                        account_id=row["id"]
                        if row["verified_at"] is None:
                            db.execute("UPDATE accounts SET verified_at=? WHERE id=?",(t,account_id))
                            db.execute("DELETE FROM account_tokens WHERE account_id=? AND purpose='verify'",(account_id,))
                            from .rewards import verified
                            verified(db,account_id)
                    else:
                        account_id="acct-"+uuid.uuid4().hex
                        code="EDGE"+secrets.token_hex(12).upper()
                        db.execute("""INSERT INTO accounts
                            (id,email,name,password_hash,verified_at,created_at,referral_code)
                            VALUES(?,?,?,?,?,?,?)""",
                            (account_id,email,name,unusable_password,t,t,code))
                        db.execute("INSERT INTO account_subscriptions(account_id,assigned_at) VALUES(?,?)",(account_id,t))
                        from .rewards import attribute, verified
                        attribute(db,account_id,attribution_kind,attribution_code)
                        from .marketing import attribute as campaign_attribute
                        campaign_attribute(db,account_id,utm_source,utm_campaign)
                        verified(db,account_id)
                        audit(db,account_id,"registered_google")
                    db.execute("INSERT INTO account_identities VALUES('google',?,?,?)",(subject,account_id,t))
                db.execute("DELETE FROM account_sessions WHERE expires_at<=?",(t,))
                db.execute("INSERT INTO account_sessions VALUES(?,?,?,?)",(digest(token),account_id,t,t+age))
                audit(db,account_id,"google_login")
        except sqlite3.IntegrityError as exc:
            raise Denied("This account is already linked to a different Google identity") from exc
        return token,age

    def throttle(self, action, subject, limit=6, window=900):
        key=digest(subject)
        t=stamp()
        with self.store.tx() as db:
            db.execute("DELETE FROM account_throttles WHERE window_start<?",(t-86400,))
            db.execute("""INSERT INTO account_throttles VALUES(?,?,?,1)
                ON CONFLICT(action,subject) DO UPDATE SET
                attempts=CASE WHEN window_start<=? THEN 1 ELSE attempts+1 END,
                window_start=CASE WHEN window_start<=? THEN excluded.window_start ELSE window_start END""",
                (action,key,t,t-window,t-window))
            count=db.execute("SELECT attempts FROM account_throttles WHERE action=? AND subject=?",(action,key)).fetchone()[0]
        if count>limit:
            raise Throttled("Too many attempts. Try again later.")

    @staticmethod
    def _token(db, account_id, purpose):
        token=secrets.token_urlsafe(32)
        db.execute("DELETE FROM account_tokens WHERE account_id=? AND purpose=?",(account_id,purpose))
        db.execute("INSERT INTO account_tokens VALUES(?,?,?,?)",(digest(token),account_id,purpose,stamp()+TOKEN_AGE))
        return token

    def register(self, name, email, password, attribution_kind=None, attribution_code=None, utm_source=None, utm_campaign=None):
        email=normalize_email(email)
        name=" ".join(name.split())
        if not 1<=len(name)<=100:
            raise Invalid("Enter your name")
        validate_password(password)
        self.throttle("register",email,3)
        encoded=password_hash(password)
        token=None
        with self.store.tx() as db:
            row=db.execute("SELECT * FROM accounts WHERE email=?",(email,)).fetchone()
            if row is None:
                account_id="acct-"+uuid.uuid4().hex
                # Random 96-bit code; UNIQUE constraint protects against collisions.
                code="EDGE"+secrets.token_hex(12).upper()
                db.execute("INSERT INTO accounts(id,email,name,password_hash,created_at,referral_code) VALUES(?,?,?,?,?,?)",
                           (account_id,email,name,encoded,stamp(),code))
                db.execute("INSERT INTO account_subscriptions(account_id,assigned_at) VALUES(?,?)",(account_id,stamp()))
                from .rewards import attribute
                attribute(db,account_id,attribution_kind,attribution_code)
                from .marketing import attribute as campaign_attribute
                campaign_attribute(db,account_id,utm_source,utm_campaign)
                token=self._token(db,account_id,"verify")
                audit(db,account_id,"registered_free")
            # Re-registering cannot alter credentials or invalidate a pending token.
        if token:
            self.mailer(email,"verify",token)

    def request_token(self, email, purpose):
        email=normalize_email(email)
        self.throttle(purpose+"_request",email,3)
        token=None
        with self.store.tx() as db:
            row=db.execute("SELECT * FROM accounts WHERE email=? AND suspended=0",(email,)).fetchone()
            if row and ((purpose=="verify" and row["verified_at"] is None) or (purpose=="reset" and row["verified_at"] is not None)):
                token=self._token(db,row["id"],purpose)
                audit(db,row["id"],purpose+"_requested")
        if token:
            self.mailer(email,purpose,token)

    def consume(self, token, purpose, password=None):
        if not TOKEN.fullmatch(token):
            raise Invalid("Invalid or expired code")
        self.throttle("consume_"+purpose,digest(token),6)
        encoded=None
        if purpose=="reset":
            validate_password(password)
            encoded=password_hash(password)
        with self.store.tx() as db:
            row=db.execute("""SELECT t.account_id FROM account_tokens t JOIN accounts a ON a.id=t.account_id
                WHERE token_hash=? AND purpose=? AND expires_at>? AND a.suspended=0""",(digest(token),purpose,stamp())).fetchone()
            if row is None:
                raise Invalid("Invalid or expired code")
            account_id=row["account_id"]
            if purpose=="verify":
                db.execute("UPDATE accounts SET verified_at=? WHERE id=? AND verified_at IS NULL",(stamp(),account_id))
                from .rewards import verified
                verified(db,account_id)
            else:
                db.execute("UPDATE accounts SET password_hash=? WHERE id=?",(encoded,account_id))
                db.execute("DELETE FROM account_sessions WHERE account_id=?",(account_id,))
            db.execute("DELETE FROM account_tokens WHERE account_id=? AND purpose=?",(account_id,purpose))
            audit(db,account_id,purpose+"_completed")

    def login(self,email,password,remember=False,otp=""):
        email=normalize_email(email)
        self.throttle("login",email,8)
        with self.store.tx() as db:
            row=db.execute("SELECT * FROM accounts WHERE email=?",(email,)).fetchone()
        encoded=row["password_hash"] if row else self.dummy_hash
        if not password_matches(password,encoded) or row is None or row["suspended"] or row["verified_at"] is None:
            raise Denied("Invalid credentials or account not verified")
        token=secrets.token_urlsafe(32)
        t=stamp()
        age=LONG_AGE if remember else SHORT_AGE
        with self.store.tx() as db:
            current=db.execute("SELECT * FROM accounts WHERE id=?",(row["id"],)).fetchone()
            if not current or current["password_hash"]!=encoded or current["suspended"] or current["verified_at"] is None:
                raise Denied("Invalid credentials or account not verified")
            if current["role"]=="admin":
                step=totp_step(current["admin_totp"],otp,t,current["last_totp_step"])
                if step is None:
                    raise Denied("Administrator authentication requires a valid authenticator code")
                db.execute("UPDATE accounts SET last_totp_step=? WHERE id=?",(step,current["id"]))
                age=min(age,SHORT_AGE)
            db.execute("DELETE FROM account_sessions WHERE expires_at<=?",(t,))
            db.execute("INSERT INTO account_sessions VALUES(?,?,?,?)",(digest(token),current["id"],t,t+age))
            audit(db,current["id"],"login")
        return token,age

    def session(self,token):
        if not isinstance(token,str) or not TOKEN.fullmatch(token):
            return None
        with self.store.tx() as db:
            row=db.execute("""SELECT a.*,p.plan FROM account_sessions s JOIN accounts a ON a.id=s.account_id
                JOIN account_subscriptions p ON p.account_id=a.id WHERE s.token_hash=? AND s.expires_at>?
                AND a.suspended=0 AND a.verified_at IS NOT NULL""",(digest(token),stamp())).fetchone()
            if not row: return None
            from .subscriptions import effective_plan
            result=public(row)
            result["plan"]=effective_plan(db,row["id"])
            return result

    def update_name(self,owner,name):
        name=" ".join(name.split())
        if not 1<=len(name)<=100: raise Invalid("Enter a valid name")
        with self.store.tx() as db:
            changed=db.execute("UPDATE accounts SET name=? WHERE id=? AND suspended=0 AND verified_at IS NOT NULL",(name,owner))
            if not changed.rowcount: raise Denied("Account unavailable")
            audit(db,owner,"profile_name_updated")
        return name

    def logout_all(self,owner):
        with self.store.tx() as db:
            db.execute("DELETE FROM account_sessions WHERE account_id=?",(owner,))
            audit(db,owner,"logout_all_sessions")

    def logout(self,token):
        if not isinstance(token,str) or not TOKEN.fullmatch(token):
            return
        with self.store.tx() as db:
            row=db.execute("SELECT account_id FROM account_sessions WHERE token_hash=?",(digest(token),)).fetchone()
            db.execute("DELETE FROM account_sessions WHERE token_hash=?",(digest(token),))
            if row:
                audit(db,row["account_id"],"logout")

def totp_code(secret, step):
    key=base64.b32decode(secret,casefold=False)
    raw=hmac.new(key,struct.pack(">Q",step),hashlib.sha1).digest()
    offset=raw[-1]&15
    return str((struct.unpack(">I",raw[offset:offset+4])[0]&0x7fffffff)%1000000).zfill(6)

def totp_step(secret,otp,t,last):
    if not secret or not re.fullmatch(r"[0-9]{6}",otp):
        return None
    for step in (t//30,t//30-1,t//30+1):
        if step>last and hmac.compare_digest(totp_code(secret,step),otp):
            return step
    return None

def provision_admin(store,email):
    """Offline operator only. Never exposed as a web endpoint."""
    email=normalize_email(email)
    secret=base64.b32encode(secrets.token_bytes(20)).decode("ascii")
    with store.tx() as db:
        row=db.execute("SELECT id,role FROM accounts WHERE email=? AND verified_at IS NOT NULL AND suspended=0",(email,)).fetchone()
        if not row or row["role"]!="user":
            raise Invalid("A verified non-admin account is required")
        db.execute("UPDATE accounts SET role='admin',admin_totp=?,last_totp_step=-1 WHERE id=?",(secret,row["id"]))
        db.execute("DELETE FROM account_sessions WHERE account_id=?",(row["id"],))
        audit(db,row["id"],"offline_admin_provisioned")
    return secret
