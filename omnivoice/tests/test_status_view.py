import unittest
from unittest.mock import Mock, patch

import status_view


class StatusViewTests(unittest.TestCase):
    def test_automatic_reads_coalesce_and_manual_refresh_is_live(self):
        loader = Mock(side_effect=[{"state": "ready"}, {"state": "stopped"}, {"state": "ready"}])
        with patch.object(status_view, "_CACHE", {}), patch.object(status_view.time, "monotonic", return_value=100) as clock:
            self.assertEqual(status_view.read_status("chatterbox", loader, True)["state"], "ready")
            self.assertEqual(status_view.read_status("chatterbox", loader, True)["state"], "ready")
            self.assertEqual(loader.call_count, 1)
            self.assertEqual(status_view.read_status("chatterbox", loader)["state"], "stopped")
            self.assertEqual(status_view.read_status("chatterbox", loader, True)["state"], "stopped")
            clock.return_value = 109
            self.assertEqual(status_view.read_status("chatterbox", loader, True)["state"], "ready")
            self.assertEqual(loader.call_count, 3)
