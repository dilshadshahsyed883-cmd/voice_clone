"""Stateless authenticated anonymous workspace cookie; no login or recovery."""
import hashlib
import hmac
import re
import secrets
import time

COOKIE_NAME = "__Host-edge_session"
SESSION_AGE = 365 * 24 * 60 * 60
TOKEN_RE = re.compile(r"([0-9a-f]{64})\.([0-9]{1,12})\.([0-9a-f]{64})")

class Sessions:
    def __init__(self, key: bytes):
        if not isinstance(key, bytes) or len(key) != 32:
            raise RuntimeError("Invalid workspace signing key")
        self.key = key

    def _signature(self, body):
        return hmac.new(self.key, body.encode("ascii"), hashlib.sha256).hexdigest()

    def issue(self, now=None):
        stamp = int(time.time() if now is None else now)
        body = secrets.token_hex(32) + "." + str(stamp + SESSION_AGE)
        return body + "." + self._signature(body)

    def owner(self, token, now=None):
        if not isinstance(token, str):
            return None
        match = TOKEN_RE.fullmatch(token)
        if not match:
            return None
        nonce, expiry, signature = match.groups()
        body = nonce + "." + expiry
        if not hmac.compare_digest(self._signature(body), signature):
            return None
        stamp = int(time.time() if now is None else now)
        if not stamp < int(expiry) <= stamp + SESSION_AGE:
            return None
        return hashlib.sha256(nonce.encode("ascii")).hexdigest()
