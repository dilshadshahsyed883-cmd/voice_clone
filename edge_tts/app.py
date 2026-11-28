"""Initial standalone CPU web runtime. Run from edge_tts/ with one worker."""
import asyncio
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

import edge_tts
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from mutagen.mp3 import MP3

ROOT = Path(__file__).resolve().parent
app = FastAPI(title="Voice.Scene Edge TTS")
_catalog = []
_catalog_at = 0.0
_catalog_lock = asyncio.Lock()
_generation_lock = asyncio.Lock()
_last_generation = 0.0

class Request(BaseModel):
    script: str = Field(min_length=1, max_length=20000)
    voice: str = Field(min_length=1, max_length=120)
    rate: int = Field(default=0, ge=-50, le=50)
    pitch: int = Field(default=0, ge=-100, le=100)
    volume: int = Field(default=0, ge=-50, le=50)

def split_script(text, limit=2600):
    # Adapted from Rajudesktop edge_voice_studio/core.py; multilingual punctuation.
    chunks, buf = [], ""
    for sentence in re.split(r"(?<=[.!?。！？؟।])\s+|\n+", text.strip()):
        sentence = sentence.strip()
        if not sentence:
            continue
        units = [sentence] if len(sentence) <= limit else re.findall(r"\S+", sentence)
        for unit in units:
            for start in range(0, len(unit), limit):
                part = unit[start:start+limit]
                if buf and len(buf) + 1 + len(part) > limit:
                    chunks.append(buf)
                    buf = ""
                buf = (buf + " " + part).strip()
    if buf:
        chunks.append(buf)
    return chunks

async def voices():
    global _catalog, _catalog_at
    async with _catalog_lock:
        if not _catalog or time.monotonic() - _catalog_at > 3600:
            try:
                rows = await asyncio.wait_for(edge_tts.list_voices(), 30)
                fresh = sorted(
                    [{"name": row["ShortName"], "locale": row["Locale"],
                      "gender": row.get("Gender", "")}
                     for row in rows if row.get("ShortName") and row.get("Locale")],
                    key=lambda row: (row["locale"], row["name"]))
                if not fresh:
                    raise RuntimeError("Empty catalog")
                _catalog, _catalog_at = fresh, time.monotonic()
            except Exception as exc:
                if not _catalog:
                    raise HTTPException(503, "Voice catalog unavailable; retry.") from exc
        return _catalog

@app.get("/")
async def home():
    return FileResponse(ROOT / "index.html")

@app.get("/healthz")
async def health():
    return {"ok": True, "service": "edge-tts-web"}

@app.get("/api/voices")
async def catalog():
    return await voices()

async def synthesize(text, req, target):
    partial = target.with_suffix(".partial.mp3")
    for attempt in range(3):
        try:
            async def stream():
                communicate = edge_tts.Communicate(text, req.voice,
                    rate=f"{req.rate:+d}%", pitch=f"{req.pitch:+d}Hz",
                    volume=f"{req.volume:+d}%")
                with partial.open("wb") as f:
                    async for event in communicate.stream():
                        if event.get("type") == "audio":
                            f.write(event["data"])
            await asyncio.wait_for(stream(), 240)
            if MP3(partial).info.length <= 0:
                raise RuntimeError("Empty audio")
            os.replace(partial, target)
            return
        except Exception:
            partial.unlink(missing_ok=True)
            if attempt == 2:
                raise
            await asyncio.sleep(1.5 * (attempt + 1))
        finally:
            partial.unlink(missing_ok=True)

async def render(req, folder):
    chunks = split_script(req.script)
    if not chunks:
        raise HTTPException(422, "Enter narration text.")
    parts = [folder / f"{i:05}.mp3" for i in range(len(chunks))]
    # Rolling, bounded parallelism. Conservative development default.
    sem = asyncio.Semaphore(3)
    async def one(i):
        async with sem:
            await synthesize(chunks[i], req, parts[i])
    tasks = [asyncio.create_task(one(i)) for i in range(len(parts))]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    manifest = folder / "parts.txt"
    manifest.write_text("".join(f"file '{p.name}'\n" for p in parts), encoding="utf-8")
    output = folder / "narration.mp3"
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "concat", "-safe", "1", "-i", str(manifest), "-c:a", "copy", str(output),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), 120)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode or MP3(output).info.length <= 0:
        raise RuntimeError("Audio merge failed")
    return output

@app.post("/api/generate")
async def generate(req: Request):
    global _last_generation
    if not req.script.strip():
        raise HTTPException(422, "Enter narration text.")
    if not shutil.which("ffmpeg"):
        raise HTTPException(503, "FFmpeg is not installed.")
    if _generation_lock.locked():
        raise HTTPException(429, "Generation is busy. Retry shortly.")
    async with _generation_lock:
        if time.monotonic() - _last_generation < 3:
            raise HTTPException(429, "Retry in a few seconds.")
        _last_generation = time.monotonic()
        if req.voice not in {v["name"] for v in await voices()}:
            raise HTTPException(422, "Select an available voice.")
        folder = Path(tempfile.mkdtemp(prefix="voice-scene-"))
        try:
            output = await render(req, folder)
            return FileResponse(output, media_type="audio/mpeg", filename="narration.mp3",
                headers={"Cache-Control": "no-store"},
                background=BackgroundTask(shutil.rmtree, folder, ignore_errors=True))
        except BaseException as exc:
            shutil.rmtree(folder, ignore_errors=True)
            if isinstance(exc, (HTTPException, asyncio.CancelledError)):
                raise
            if not isinstance(exc, Exception):
                raise
            raise HTTPException(502, "Narration generation failed. Please retry.") from exc
