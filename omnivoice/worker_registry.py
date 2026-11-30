"""Durable worker configuration staging; never starts or routes a GPU."""
import json
import re
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import voice_clone_api as vc

router = APIRouter(prefix="/tts/api/clone")
Engine = Literal["omnivoice", "chatterbox"]
DEFAULT = {"endpoint_url": "", "organization": "", "project": "", "group": "",
           "threshold": 8, "timer": 20, "exclusive": True}


class WorkerSelection(BaseModel):
    worker: Engine


class ChatterboxPatch(BaseModel):
    endpoint_url: str | None = Field(default=None, min_length=8, max_length=500)
    organization: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    project: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    group: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    threshold: int | None = Field(default=None, ge=1, le=100)
    timer: int | None = Field(default=None, ge=5, le=600)
    exclusive: bool | None = None
    salad_api_key: str = Field(default="", max_length=4096)
    api_token: str = Field(default="", max_length=4096)


class ChatterboxConfig(BaseModel):
    endpoint_url: str = Field(min_length=8, max_length=500)
    organization: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    project: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    group: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    threshold: int = Field(default=8, ge=1, le=100)
    timer: int = Field(default=20, ge=5, le=600)
    exclusive: bool = True
    salad_api_key: str = Field(default="", max_length=4096)
    api_token: str = Field(default="", max_length=4096)


def migrate(con):
    con.execute("""CREATE TABLE IF NOT EXISTS voice_worker_view (
        id INTEGER PRIMARY KEY CHECK(id=1),
        worker TEXT NOT NULL CHECK(worker IN ('omnivoice','chatterbox')))""")
    con.execute("INSERT OR IGNORE INTO voice_worker_view VALUES(1,'omnivoice')")
    con.execute("""CREATE TABLE IF NOT EXISTS voice_worker_staged (
        worker TEXT PRIMARY KEY CHECK(worker='chatterbox'), value TEXT NOT NULL)""")


def secret_path():
    # Do not share or overwrite the existing OmniVoice credentials.
    return vc.ROOT / "worker-secrets" / "chatterbox.json"


def secrets():
    path = secret_path()
    if not path.exists():
        return {}
    return json.loads(path.read_text("utf-8"))


def public(con):
    migrate(con)
    worker = con.execute("SELECT worker FROM voice_worker_view WHERE id=1").fetchone()[0]
    row = con.execute("SELECT value FROM voice_worker_staged WHERE worker='chatterbox'").fetchone()
    config = {**DEFAULT, **(json.loads(row[0]) if row else {})}
    keys = secrets()
    return {"ok": True, "selected_config": worker, "active_engine": "omnivoice",
            "workers": ["omnivoice", "chatterbox"],
            "chatterbox": {**config, "saved": bool(row),
                           "salad_api_key_configured": bool(keys.get("salad_api_key")),
                           "api_token_configured": bool(keys.get("api_token")),
                           "production_ready": False}}


@router.get("/workers")
def get_workers():
    with vc.db() as con:
        return public(con)


@router.post("/workers/selection")
def select_worker(payload: WorkerSelection):
    with vc.db() as con:
        migrate(con)
        con.execute("UPDATE voice_worker_view SET worker=? WHERE id=1", (payload.worker,))
        return public(con)


@router.post("/workers/chatterbox/config")
def save_chatterbox(payload: ChatterboxConfig):
    return patch_chatterbox(ChatterboxPatch(**payload.model_dump()))


@router.patch("/workers/chatterbox/config")
def patch_chatterbox(payload: ChatterboxPatch):
    from salad_lifecycle import settings as omni_lifecycle_settings
    changes = payload.model_dump(exclude_none=True, exclude={"salad_api_key", "api_token"})
    if "endpoint_url" in changes:
        try:
            endpoint = vc._validate_salad_endpoint(changes["endpoint_url"])
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        if endpoint != "https://" + endpoint.split("://", 1)[1].split("/", 1)[0]:
            raise HTTPException(400, "Use the dedicated Salad gateway root URL")
        changes["endpoint_url"] = endpoint
    with vc.db() as con:
        con.execute("BEGIN IMMEDIATE")
        migrate(con)
        row = con.execute("SELECT value FROM voice_worker_staged WHERE worker='chatterbox'").fetchone()
        config = {**DEFAULT, **(json.loads(row[0]) if row else {}), **changes}
        endpoint = config["endpoint_url"]
        omni = vc.effective_omnivoice_config()
        omni_endpoint = str(omni.get("saved_endpoint_url") or omni.get("endpoint_url") or "").rstrip("/")
        if omni_endpoint and endpoint == omni_endpoint:
            raise HTTPException(409, "Chatterbox must use a separate Salad endpoint")
        old = omni_lifecycle_settings(con)
        if all(config[k] and config[k] == old.get(k) for k in ("organization", "project", "group")):
            raise HTTPException(409, "Chatterbox must use a separate Salad container group")
        keys = secrets()
        for field in ("salad_api_key", "api_token"):
            value = getattr(payload, field).strip()
            if value:
                if re.search(r"[\x00-\x1f\x7f]", value):
                    raise HTTPException(400, "Invalid credential characters")
                keys[field] = value
        if keys:
            vc._atomic_write(secret_path(), json.dumps(keys) + "\n", mode=0o600)
        con.execute("INSERT OR REPLACE INTO voice_worker_staged VALUES('chatterbox',?)",
                    (json.dumps(config),))
        return public(con)
