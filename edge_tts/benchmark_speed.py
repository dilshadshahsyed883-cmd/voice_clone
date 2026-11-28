"""Opt-in live benchmark; never touches production history or preferences."""
import argparse
import asyncio
import json
import statistics
import shutil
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
FASTER_PROFILES = {
    "reference": (1500, 15, True),
    "fast20": (1000, 20, True),
    "fast25": (800, 25, True),
    "fast32": (650, 32, True),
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
    profiles = FASTER_PROFILES if args.suite == 'faster' else PROFILES
    results = {p: [] for p in profiles}
    with tempfile.TemporaryDirectory(prefix="edge-speed-") as tmp:
        root = Path(tmp)
        if shutil.disk_usage(root).free < 1024**3:
            raise RuntimeError("At least 1 GiB free disk required for isolated benchmark")
        for trial in range(args.trials):
            # Increase concurrency gradually. Stop escalation on failure/throttling.
            order = list(profiles) if args.suite == "faster" or trial % 2 == 0 else list(reversed(profiles))
            for profile in order:
                size, streams, adaptive = profiles[profile]
                run_root = root / f"{profile}-{trial}"
                run_root.mkdir()
                limits = []
                start = time.monotonic()
                row = dict(profile=profile, trial=trial+1, characters=len(script), chunks=len(split_script(script, size)), chunk_size=size, max_parallel=streams)
                try:
                    path = await asyncio.wait_for(render_job(
                        job_id=f"{profile}-{trial}", script=script, voice=voice,
                        cache_dir=run_root/"cache", output_dir=run_root/"audio", catalog=catalog,
                        chunk_size=size, parallel_chunks=streams, adaptive_throttle=adaptive,
                        experimental_speed=args.suite == "faster",
                        throttle_notice=limits.append), timeout=args.timeout)
                    row.update(status="pass", seconds=round(time.monotonic()-start, 3),
                               audio_ms=verify_mp3(path), bytes=path.stat().st_size,
                               throttle_limits=limits)
                except Exception as exc:
                    row.update(status="fail", seconds=round(time.monotonic()-start, 3),
                               error=type(exc).__name__ + ": " + str(exc), throttle_limits=limits)
                print(json.dumps(row), flush=True)
                results[profile].append(row)
                shutil.rmtree(run_root)
                if args.suite == "faster" and (row["status"] != "pass" or limits):
                    print("BENCHMARK_STOPPED=FAILURE_OR_THROTTLING", flush=True)
                    return 1
                await asyncio.sleep(15 if args.suite == "faster" else 10)
    if any(r["status"] != "pass" for rows in results.values() for r in rows):
        print("BENCHMARK=INCONCLUSIVE")
        return 1
    times = {k:statistics.median(r["seconds"] for r in v) for k,v in results.items()}
    durations = {k:statistics.median(r["audio_ms"] for r in v) for k,v in results.items()}
    if args.suite == "faster":
        reference = durations["reference"]
        comparison = {k: {
            "median_seconds": round(times[k], 3),
            "time_reduction_pct": round(100*(1-times[k]/times["reference"]), 2),
            "audio_duration_delta_pct": round(100*abs(durations[k]-reference)/reference, 3)
        } for k in profiles}
        print(json.dumps({"comparison":comparison, "voice":voice, "trials_per_profile":args.trials}), flush=True)
        print("BENCHMARK=PASS")
        return 0
    gain = 100*(1-times["candidate"]/times["baseline"])
    duration_delta = abs(durations["candidate"]-durations["baseline"])/durations["baseline"]
    print(json.dumps({"median_seconds":times,"candidate_time_reduction_pct":round(gain,2),
                      "audio_duration_delta_pct":round(100*duration_delta,2),
                      "voice":voice,"trials_per_profile":args.trials}), flush=True)
    print("BENCHMARK=PASS")
    return 0

if __name__ == "__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--suite", choices=("original", "faster"), default="original")
    p.add_argument("--script", help="Optional non-sensitive representative UTF-8 script")
    p.add_argument("--voice")
    p.add_argument("--trials", type=int, choices=(1,2,3), default=2)
    p.add_argument("--timeout", type=int, choices=(120,240,360), default=360)
    raise SystemExit(asyncio.run(main(p.parse_args())))
