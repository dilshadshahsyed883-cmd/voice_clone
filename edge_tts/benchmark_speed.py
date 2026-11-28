"""Opt-in live benchmark; never touches production history or preferences."""
import argparse
import asyncio
import json
import statistics
import tempfile
import time
from pathlib import Path

from edge_tts.catalog import VoiceCatalog
from edge_tts.core import split_script, validate_script
from edge_tts.engine import render_job, verify_mp3

PROFILES = {
    "baseline": (2600, 10, False),
    "candidate": (1500, 15, True),
}
SENTENCES = (
    "A clear narration helps listeners follow a complex story from beginning to end. "
    "Each sentence introduces a new idea, and the natural rhythm keeps the explanation engaging. "
    "The next section adds useful context, compares alternatives, and summarizes the important details. "
    "Consistent voice quality matters as much as speed when producing audio for a finished video. "
)

async def main(args):
    script = validate_script(Path(args.script).read_text(encoding="utf-8") if args.script else (SENTENCES * 60)[:19800].rsplit(" ", 1)[0])
    catalog = VoiceCatalog()
    voices = await catalog.list()
    voice = args.voice or next(v["id"] for v in voices if v["locale"] == "en-US")
    await catalog.require(voice)
    results = {p: [] for p in PROFILES}
    with tempfile.TemporaryDirectory(prefix="edge-speed-") as tmp:
        root = Path(tmp)
        for trial in range(args.trials):
            order = list(PROFILES) if trial % 2 == 0 else list(reversed(PROFILES))
            for profile in order:
                size, streams, adaptive = PROFILES[profile]
                limits = []
                start = time.monotonic()
                row = dict(profile=profile, trial=trial+1, characters=len(script), chunks=len(split_script(script, size)), chunk_size=size, max_parallel=streams)
                try:
                    path = await asyncio.wait_for(render_job(
                        job_id=f"{profile}-{trial}", script=script, voice=voice,
                        cache_dir=root/"cache", output_dir=root/"audio", catalog=catalog,
                        chunk_size=size, parallel_chunks=streams, adaptive_throttle=adaptive,
                        throttle_notice=limits.append), timeout=args.timeout)
                    row.update(status="pass", seconds=round(time.monotonic()-start, 3),
                               audio_ms=verify_mp3(path), bytes=path.stat().st_size,
                               throttle_limits=limits)
                except Exception as exc:
                    row.update(status="fail", seconds=round(time.monotonic()-start, 3),
                               error=type(exc).__name__ + ": " + str(exc), throttle_limits=limits)
                print(json.dumps(row), flush=True)
                results[profile].append(row)
                await asyncio.sleep(10)
    if any(r["status"] != "pass" for rows in results.values() for r in rows):
        print("BENCHMARK=INCONCLUSIVE")
        return 1
    times = {k:statistics.median(r["seconds"] for r in v) for k,v in results.items()}
    durations = {k:statistics.median(r["audio_ms"] for r in v) for k,v in results.items()}
    gain = 100*(1-times["candidate"]/times["baseline"])
    duration_delta = abs(durations["candidate"]-durations["baseline"])/durations["baseline"]
    print(json.dumps({"median_seconds":times,"candidate_time_reduction_pct":round(gain,2),
                      "audio_duration_delta_pct":round(100*duration_delta,2),
                      "voice":voice,"trials_per_profile":args.trials}), flush=True)
    print("BENCHMARK=PASS")
    return 0

if __name__ == "__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--script", help="Optional non-sensitive representative UTF-8 script")
    p.add_argument("--voice")
    p.add_argument("--trials", type=int, choices=(1,2,3), default=2)
    p.add_argument("--timeout", type=int, choices=(120,240,360), default=360)
    raise SystemExit(asyncio.run(main(p.parse_args())))
