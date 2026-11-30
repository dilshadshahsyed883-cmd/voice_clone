"""Opt-in dedicated-group auto-start; no unverified automatic shutdown."""
import logging
import os
import re
import time
import requests
from voice_clone_api import db, effective_omnivoice_config, _read_secret, omnivoice_salad_key_file

API = "https://api.salad.com/api/public"
LOG = logging.getLogger(__name__)
LAST_POLL = 0.0

def group_path():
    if os.environ.get("OMNI_SALAD_AUTO_START") != "1" or os.environ.get("OMNI_SALAD_DEDICATED") != "1":
        return ""
    names = [os.environ.get("OMNI_SALAD_" + s, "") for s in ("ORGANIZATION", "PROJECT", "CONTAINER_GROUP")]
    if not all(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", n) for n in names):
        return ""
    return "/organizations/{}/projects/{}/containers/{}".format(*names)

def tick():
    global LAST_POLL
    path = group_path()
    if not path or not effective_omnivoice_config().get("endpoint_url"):
        return
    if time.monotonic() - LAST_POLL < 10:
        return
    LAST_POLL = time.monotonic()
    key = _read_secret(omnivoice_salad_key_file())
    if not key:
        return
    headers = {"Salad-Api-Key": key, "Accept": "application/json", "Cache-Control": "no-cache"}
    try:
        r = requests.get(API + path, headers=headers, timeout=(3, 8), allow_redirects=False)
        if r.status_code != 200:
            return
        group = r.json()
        if not isinstance(group, dict) or type(group.get("replicas")) is not int or group["replicas"] != 1:
            return
        if group.get("autostart_policy") is not False or group.get("pending_change"):
            return
        container = group.get("container")
        image = os.environ.get("OMNI_SALAD_IMAGE", "")
        if not re.fullmatch(r".+@sha256:[a-f0-9]{64}", image) or not isinstance(container, dict) or container.get("image") != image:
            return
        state = group.get("current_state", {}).get("status")
        with db() as con:
            con.execute("BEGIN IMMEDIATE")
            con.execute("CREATE TABLE IF NOT EXISTS omni_salad_start_intent (group_path TEXT PRIMARY KEY, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
            if state == "running":
                con.execute("DELETE FROM omni_salad_start_intent WHERE group_path=?", (path,))
                return
            if state != "stopped":
                return
            pending = con.execute("SELECT 1 FROM jobs WHERE engine='omnivoice' AND status='waiting_worker' AND COALESCE(queue_paused,0)=0 LIMIT 1").fetchone()
            if not pending:
                return
            if not con.execute("INSERT OR IGNORE INTO omni_salad_start_intent(group_path) VALUES(?)", (path,)).rowcount:
                return
        r = requests.post(API + path + "/start", headers=headers, timeout=(3, 8), allow_redirects=False)
        if r.status_code not in (200, 202, 204):
            LOG.warning("Salad start rejected: HTTP %s; inspect group before resetting intent", r.status_code)
    except (requests.RequestException, ValueError, TypeError, AttributeError) as exc:
        LOG.warning("Salad auto-start state uncertain: %s", type(exc).__name__)
