"""Regression: make sure actual SDK exports resolve without a network call."""
import inspect
import unittest
from importlib.metadata import distribution
from pathlib import Path
import edge_tts

class SDKBindingTests(unittest.TestCase):
    def test_real_sdk_exports(self):
        installed = Path(distribution("edge-tts").locate_file("edge_tts")).resolve()
        self.assertEqual(Path(inspect.getfile(edge_tts.Communicate)).resolve().parent, installed)
        self.assertEqual(Path(inspect.getfile(edge_tts.list_voices)).resolve().parent, installed)
        self.assertTrue(inspect.iscoroutinefunction(edge_tts.list_voices))
        self.assertTrue(callable(edge_tts.Communicate))
