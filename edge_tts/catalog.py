"""Dynamic multilingual Edge voice catalog; no English-only filter."""
from __future__ import annotations

import asyncio
import time
from babel import Locale, UnknownLocaleError

def normalize_voice(row: dict) -> dict:
    identifier = row.get("ShortName", "")
    locale = row.get("Locale", "")
    if not identifier or not locale:
        raise ValueError("Incomplete voice record")
    try:
        loc = Locale.parse(locale, sep="-")
        language = loc.get_language_name("en") or loc.language
        country = loc.get_territory_name("en") or loc.territory or locale
    except (ValueError, LookupError, UnknownLocaleError):
        language = locale.split("-")[0]
        country = locale
    return {"id": identifier, "name": identifier.split("-")[-1].removesuffix("Neural"),
            "locale": locale, "language": language, "country": country,
            "gender": row.get("Gender", "")}

class VoiceCatalog:
    def __init__(self, ttl_seconds: float = 3600):
        self.ttl = ttl_seconds
        self._voices = []
        self._expires = 0.0
        self._lock = asyncio.Lock()

    async def list(self, refresh: bool = False) -> list[dict]:
        import edge_tts
        async with self._lock:
            if refresh or not self._voices or time.monotonic() >= self._expires:
                try:
                    rows = await asyncio.wait_for(edge_tts.list_voices(), timeout=30)
                    voices = {}
                    for row in rows:
                        if row.get("ShortName") and row.get("Locale"):
                            voice = normalize_voice(row)
                            voices[voice["id"]] = voice
                    if not voices:
                        raise RuntimeError("Edge voice catalog is empty")
                    self._voices = sorted(voices.values(), key=lambda v: (v["name"].casefold(), v["locale"]))
                    self._expires = time.monotonic() + self.ttl
                except Exception:
                    if not self._voices:
                        raise
                    # Keep last known catalog available on transient upstream failure.
                    self._expires = time.monotonic() + 60
            return [dict(v) for v in self._voices]

    async def require(self, voice_id: str) -> dict:
        voices = await self.list()
        for voice in voices:
            if voice["id"] == voice_id:
                return voice
        raise ValueError("Select an available Edge TTS voice")

    async def filters(self) -> dict:
        voices = await self.list()
        return {key: sorted({v[key] for v in voices if v[key]})
                for key in ("gender", "language", "country")}
