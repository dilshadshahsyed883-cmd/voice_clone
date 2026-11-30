"""Coalesce automatic UI status reads across tabs in the single web process.
Explicit refreshes and lifecycle/dispatch safety checks always use live status.
"""
import threading
import time

_LOCKS = {key: threading.Lock() for key in ("omnivoice-lifecycle", "omnivoice-connection", "chatterbox")}
_CACHE = {}
TTL_SECONDS = 8


def read_status(key, loader, cached=False):
    with _LOCKS[key]:
        entry = _CACHE.get(key)
        if cached and entry is not None and time.monotonic() - entry[0] < TTL_SECONDS:
            return entry[1]
        value = loader()
        _CACHE[key] = (time.monotonic(), value)
        return value
