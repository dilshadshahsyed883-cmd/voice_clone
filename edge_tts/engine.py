"""Async CPU-only Edge narration engine adapted from Rajudesktop.

The web job worker owns scheduling, persisted state and exclusive per-job execution.
A stable job ID preserves verified chunks across retries/restarts.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

from .core import MAX_CHUNK, split_script, validate_script
from .catalog import VoiceCatalog

SYNTH_TIMEOUT_SECONDS = 240.0
MAX_ATTEMPTS = 3
DEFAULT_STREAMS = 10

class RenderStopped(Exception):
    pass

def ffmpeg_path() -> str:
    import shutil
    binary = shutil.which("ffmpeg")
    if binary:
        return binary
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def audio_duration_ms(path: Path) -> int:
    from mutagen.mp3 import MP3
    return int(MP3(path).info.length * 1000)


def concat_mp3(parts: list[Path], output: Path, executable: str | None = None) -> None:
    if not parts:
        raise ValueError("Cannot merge an empty narration")
    binary = executable or ffmpeg_path()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        manifest = Path(tmp) / "parts.ffconcat"
        lines = ["ffconcat version 1.0"]
        for p in parts:
            if not p.is_file() or p.stat().st_size == 0:
                raise RuntimeError(f"Empty voice segment: {p.name}")
            safe_path = str(p.resolve()).replace("\\", "/").replace("'", "'\\''")
            lines.append("file '" + safe_path + "'")
        manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")
        candidate = Path(tmp) / "final.mp3"
        result = subprocess.run(
            [binary, "-hide_banner", "-loglevel", "error", "-y",
             "-f", "concat", "-safe", "0", "-i", str(manifest),
             "-c:a", "copy", str(candidate)],
            capture_output=True, text=True, timeout=3600)
        if result.returncode or not candidate.is_file() or candidate.stat().st_size == 0:
            raise RuntimeError("Audio merge failed: " + result.stderr[-800:])
        os.replace(candidate, output)


async def synthesize_chunk(text: str, voice: str, rate: int, pitch: int,
                           volume: int, target: Path,
                           stopped: Callable[[], bool] = lambda: False) -> list[dict]:
    """Write a .part file and atomically promote it only when stream is complete."""
    import edge_tts
    part = target.with_suffix(".partial.mp3")
    boundaries: list[dict] = []
    written = 0
    communicate = edge_tts.Communicate(
        text, voice=voice, rate=f"{rate:+d}%", pitch=f"{pitch:+d}Hz",
        volume=f"{volume:+d}%")
    try:
        with part.open("wb") as f:
            async for event in communicate.stream():
                if stopped():
                    raise RenderStopped("Narration paused")
                if event.get("type") == "audio":
                    written += len(event["data"])
                    if written > 4 * 1024**2:
                        raise RuntimeError("Audio chunk size limit exceeded")
                    f.write(event["data"])
                elif event.get("type") == "WordBoundary":
                    boundaries.append({
                        "text": event.get("text", ""),
                        "offset": event.get("offset", 0),
                        "duration": event.get("duration", 0),
                    })
        if not part.is_file() or part.stat().st_size == 0:
            raise RuntimeError("Voice service returned empty audio")
        os.replace(part, target)
        return boundaries
    finally:
        part.unlink(missing_ok=True)



def verify_mp3(path: Path) -> int:
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError("Empty audio")
    duration = audio_duration_ms(path)
    if duration <= 0:
        raise RuntimeError("Invalid audio duration")
    return duration

def validate_controls(rate: int, pitch: int, volume: int) -> None:
    for value, lo, hi in ((rate, -50, 50), (pitch, -100, 100), (volume, -50, 50)):
        if type(value) is not int or not lo <= value <= hi:
            raise ValueError("Voice control outside supported range")

def work_signature(text: str, voice: str, rate: int, pitch: int, volume: int,
                   chunk_size: int) -> str:
    return hashlib.sha256(json.dumps([1, text, voice, rate, pitch, volume, chunk_size],
                                    ensure_ascii=False).encode("utf-8")).hexdigest()

async def render_job(
    *, job_id: str, script: str, voice: str, cache_dir: Path, output_dir: Path,
    catalog: VoiceCatalog, rate: int = 0, pitch: int = 0, volume: int = 0,
    chunk_size: int = MAX_CHUNK, parallel_chunks: int = DEFAULT_STREAMS,
    stopped: Callable[[], bool] = lambda: False,
    progress: Callable[[int, int], None] = lambda done, total: None,
    synthesis=synthesize_chunk, merge=concat_mp3, verify=verify_mp3,
    adaptive_throttle: bool = False, throttle_notice: Callable[[int], None] = lambda limit: None,
    experimental_speed: bool = False,
) -> Path:
    """Return verified MP3, in original script order. Exceptions are caller-visible."""
    if not isinstance(job_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", job_id):
        raise ValueError("Invalid job ID")
    text = validate_script(script)
    validate_controls(rate, pitch, volume)
    min_chunk, max_streams = (650, 32) if experimental_speed else (800, 20)
    if experimental_speed and not adaptive_throttle:
        raise ValueError("Experimental speed requires adaptive throttling")
    if type(chunk_size) is not int or not min_chunk <= chunk_size <= MAX_CHUNK:
        raise ValueError(f"Chunk size must be {min_chunk}-{MAX_CHUNK}")
    if type(parallel_chunks) is not int or not 1 <= parallel_chunks <= max_streams:
        raise ValueError(f"Parallel chunks must be 1-{max_streams}")
    await catalog.require(voice)
    chunks = split_script(text, chunk_size)
    if experimental_speed and len(chunks) > 64:
        raise ValueError("Experimental benchmark limited to 64 chunks")
    signature = work_signature(text, voice, rate, pitch, volume, chunk_size)
    work = Path(cache_dir) / (job_id + "-" + signature)
    work.mkdir(parents=True, exist_ok=True)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    destination = out / (job_id + ".mp3")
    stage = out / (job_id + ".partial.mp3")

    def check():
        if stopped():
            raise RenderStopped("Narration stopped")

    # Admission is per synthesis attempt, including retries. Already running
    # streams finish naturally when the limit falls; new ones wait.
    stream_limit = parallel_chunks
    active_streams = 0
    next_admission = 0.0
    gate = asyncio.Condition()

    def is_throttled(exc):
        # aiohttp handshake/client errors expose status; only explicit
        # throttling responses reduce concurrency, not arbitrary failures.
        return getattr(exc, "status", None) == 429 or getattr(exc, "status_code", None) == 429

    async def acquire_stream():
        nonlocal active_streams
        async with gate:
            while True:
                check()
                delay = next_admission - asyncio.get_running_loop().time()
                if active_streams < stream_limit and delay <= 0:
                    active_streams += 1
                    return
                if delay > 0:
                    try:
                        await asyncio.wait_for(gate.wait(), min(delay, 0.5))
                    except asyncio.TimeoutError:
                        pass
                else:
                    await gate.wait()

    async def release_stream(exc=None):
        nonlocal active_streams, stream_limit, next_admission
        async with gate:
            active_streams -= 1
            if adaptive_throttle and exc is not None and is_throttled(exc):
                new_limit = max(1, stream_limit // 2)
                if new_limit != stream_limit:
                    stream_limit = new_limit
                    throttle_notice(stream_limit)
                next_admission = max(next_admission, asyncio.get_running_loop().time() + 5.0)
            gate.notify_all()

    async def one(index: int) -> int:
        check()
        target = work / f"{index:05}.mp3"
        try:
            verify(target)
            return index
        except Exception:
            target.unlink(missing_ok=True)
        last = None
        for attempt in range(MAX_ATTEMPTS):
            check()
            try:
                await acquire_stream()
                error = None
                try:
                    await asyncio.wait_for(synthesis(chunks[index], voice, rate, pitch, volume,
                                                     target, stopped), timeout=SYNTH_TIMEOUT_SECONDS)
                except BaseException as exc:
                    error = exc
                    raise
                finally:
                    await release_stream(error)
                verify(target)
                check()
                return index
            except RenderStopped:
                raise
            except Exception as exc:
                target.unlink(missing_ok=True)
                last = exc
                if attempt + 1 < MAX_ATTEMPTS:
                    await asyncio.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"Chunk {index + 1}/{len(chunks)} failed after 3 attempts: "
                           f"{type(last).__name__}") from last

    pending = set()
    next_index = 0
    done_count = 0

    def fill():
        nonlocal next_index
        check()
        while next_index < len(chunks) and len(pending) < parallel_chunks:
            pending.add(asyncio.create_task(one(next_index)))
            next_index += 1

    progress(0, len(chunks))
    try:
        fill()
        while pending:
            check()
            finished, remaining = await asyncio.wait(pending, timeout=0.5,
                                                      return_when=asyncio.FIRST_COMPLETED)
            pending = remaining
            if not finished:
                continue
            outcomes = await asyncio.gather(*finished, return_exceptions=True)
            done_count += sum(isinstance(x, int) for x in outcomes)
            progress(done_count, len(chunks))
            for result in outcomes:
                if isinstance(result, BaseException):
                    raise result
            fill()
    finally:
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    check()
    parts = [work / f"{i:05}.mp3" for i in range(len(chunks))]
    stage.unlink(missing_ok=True)
    try:
        # FFmpeg is blocking; leave the event loop responsive during merging.
        task = asyncio.create_task(asyncio.to_thread(merge, parts, stage))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            # Wait for FFmpeg before removing its staging output.
            await asyncio.gather(task, return_exceptions=True)
            raise
        verify(stage)
        check()
        os.replace(stage, destination)
        return destination
    finally:
        stage.unlink(missing_ok=True)

async def generate_preview(*, text: str, voice: str, target: Path,
                           catalog: VoiceCatalog, rate: int = 0,
                           pitch: int = 0, volume: int = 0) -> Path:
    await catalog.require(voice)
    validate_controls(rate, pitch, volume)
    sample = " ".join(validate_script(text).split())[:480]
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    await asyncio.wait_for(synthesize_chunk(sample, voice, rate, pitch, volume, target),
                           timeout=SYNTH_TIMEOUT_SECONDS)
    try:
        verify_mp3(target)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return target
