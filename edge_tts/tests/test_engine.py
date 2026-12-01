import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from edge_tts.core import split_script, validate_script
from edge_tts.catalog import normalize_voice
from edge_tts.engine import render_job, RenderStopped, work_signature

class Catalog:
    async def require(self, voice):
        if voice != "ur-PK-UzmaNeural":
            raise ValueError("Unknown voice")

def verify(path):
    if not path.is_file() or not path.read_bytes():
        raise RuntimeError("Empty audio")
    return 1

def merge(parts, target):
    target.write_bytes(b"|".join(p.read_bytes() for p in parts))

class EngineTests(unittest.IsolatedAsyncioTestCase):
    def test_split_and_limit(self):
        self.assertEqual(len(validate_script("x" * 60000)), 60000)
        with self.assertRaisesRegex(ValueError, "60,000"):
            validate_script("x" * 60001)
        chunks = split_script("Alpha. " * 400, 800)
        self.assertTrue(all(len(c) <= 800 for c in chunks))
        self.assertEqual(" ".join(chunks), ("Alpha. " * 400).strip())

    def test_multilingual_catalog(self):
        v = normalize_voice({"ShortName":"ur-PK-UzmaNeural", "Locale":"ur-PK", "Gender":"Female"})
        self.assertEqual((v["language"], v["country"]), ("Urdu", "Pakistan"))

    def test_signature_includes_chunk_size(self):
        self.assertNotEqual(work_signature("a", "v", 0, 0, 0, 800),
                            work_signature("a", "v", 0, 0, 0, 2600))

    async def test_rolling_order_and_cache(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            text = " ".join(("A"*790+".", "B"*790+".", "C"*790+"."))
            calls = []
            active = 0
            peak = 0
            async def synth(chunk, voice, rate, pitch, volume, target, stopped):
                nonlocal active, peak
                calls.append(chunk[0])
                active += 1
                peak = max(peak, active)
                try:
                    await asyncio.sleep(0.03 if chunk[0]=="A" else 0.001)
                    target.write_bytes(chunk[0].encode())
                finally:
                    active -= 1
            args = dict(job_id="test", script=text, voice="ur-PK-UzmaNeural",
                        cache_dir=root/"cache", output_dir=root/"out", catalog=Catalog(),
                        chunk_size=800, parallel_chunks=2, synthesis=synth,
                        merge=merge, verify=verify)
            output = await render_job(**args)
            self.assertEqual(output.read_bytes(), b"A|B|C")
            self.assertEqual(peak, 2)
            self.assertEqual(len(calls), 3)
            await render_job(**args)
            self.assertEqual(len(calls), 3)

    async def test_retry_exhaustion_no_final_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            calls = []
            async def synth(*args):
                calls.append(1)
                raise OSError("network")
            original_sleep = asyncio.sleep
            async def fast_sleep(delay):
                await original_sleep(0)
            with patch("edge_tts.engine.asyncio.sleep", fast_sleep):
                with self.assertRaisesRegex(RuntimeError, "3 attempts"):
                    await render_job(job_id="fail", script="Test", voice="ur-PK-UzmaNeural",
                                     cache_dir=root/"cache", output_dir=root/"out",
                                     catalog=Catalog(), synthesis=synth, merge=merge, verify=verify)
            self.assertEqual(len(calls), 3)
            self.assertFalse((root/"out"/"fail.mp3").exists())

    async def test_adaptive_throttle_reduces_limit(self):
        class Throttled(Exception):
            status = 429
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            seen = []
            attempts = {}
            async def synth(chunk, voice, rate, pitch, volume, target, stopped):
                attempts[chunk[0]] = attempts.get(chunk[0], 0) + 1
                if chunk[0] == "A" and attempts["A"] == 1:
                    raise Throttled()
                target.write_bytes(chunk[0].encode())
            output = await render_job(
                job_id="adaptive", script=" ".join(x*790+"." for x in "ABCD"),
                voice="ur-PK-UzmaNeural", cache_dir=root/"cache", output_dir=root/"out",
                catalog=Catalog(), chunk_size=800, parallel_chunks=4,
                adaptive_throttle=True, throttle_notice=seen.append,
                synthesis=synth, merge=merge, verify=verify)
            self.assertEqual(seen, [2])
            self.assertEqual(attempts["A"], 2)
            self.assertEqual(output.read_bytes(), b"A|B|C|D")

    async def test_experimental_speed_limits_are_opt_in(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            async def synth(chunk, voice, rate, pitch, volume, target, stopped):
                target.write_bytes(chunk.encode())
            args = dict(job_id="speed", script="Hello.", voice="ur-PK-UzmaNeural",
                        cache_dir=root/"cache", output_dir=root/"out", catalog=Catalog(),
                        synthesis=synth, merge=merge, verify=verify)
            with self.assertRaises(ValueError):
                await render_job(**args, chunk_size=650, parallel_chunks=32)
            with self.assertRaises(ValueError):
                await render_job(**args, chunk_size=650, parallel_chunks=32, experimental_speed=True)
            output = await render_job(**args, chunk_size=650, parallel_chunks=32,
                                      experimental_speed=True, adaptive_throttle=True)
            self.assertEqual(output.read_bytes(), b"Hello.")
            with self.assertRaises(ValueError):
                await render_job(**args, chunk_size=649, parallel_chunks=32,
                                 experimental_speed=True, adaptive_throttle=True)
            with self.assertRaises(ValueError):
                await render_job(**args, chunk_size=650, parallel_chunks=33,
                                 experimental_speed=True, adaptive_throttle=True)

    async def test_stop_and_invalid_voice(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            kwargs=dict(job_id="stop", script="Test", cache_dir=root/"cache",
                        output_dir=root/"out", catalog=Catalog(), stopped=lambda: True)
            with self.assertRaises(RenderStopped):
                await render_job(voice="ur-PK-UzmaNeural", **kwargs)
            with self.assertRaises(ValueError):
                await render_job(voice="bad", **kwargs)

if __name__ == "__main__":
    unittest.main()
