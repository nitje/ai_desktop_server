import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import psu_power_history


class PsuPowerHistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "psu_power_history.json"
        self.history = psu_power_history.PsuPowerHistory(self.path, lambda: {"power_w": 78.0})

    def test_records_and_restores_samples_and_rating(self):
        now = time.time()
        self.assertTrue(self.history.record(78.0, now - 60))
        self.assertTrue(self.history.record(90.5, now))
        self.history.set_rating(1500)
        restored = psu_power_history.PsuPowerHistory(self.path, lambda: None)
        self.assertEqual(restored.status()["rated_power_w"], 1500)
        self.assertEqual([item["watts"] for item in restored.status()["samples"]], [78.0, 90.5])

    def test_prunes_old_samples_and_ignores_missing_readings(self):
        now = time.time()
        self.history.record(30, now - psu_power_history.HISTORY_SECONDS - 1)
        self.history.record(78, now)
        self.assertFalse(self.history.record(None, now))
        self.assertEqual(len(self.history.status()["samples"]), 1)
        self.assertEqual(len(json.loads(self.path.read_text())["samples"]), 1)

    def test_hardware_rating_fallback_and_validation(self):
        self.assertEqual(self.history.effective_rating(1000), 1000)
        self.assertEqual(self.history.effective_rating(), 1500)
        self.history.set_rating(1200)
        self.assertEqual(self.history.effective_rating(1000), 1200)
        for value in (None, True, 99, 5001, 1200.5, "not-a-number"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.history.set_rating(value)

    def test_sampling_without_browser(self):
        with patch.object(psu_power_history, "SAMPLE_SECONDS", 0.02):
            self.history.start()
            try:
                for _ in range(50):
                    if self.path.exists() and self.history.status()["samples"]:
                        break
                    time.sleep(0.01)
                self.assertTrue(self.history.status()["samples"])
                self.assertTrue(self.path.exists())
            finally:
                self.history.stop()


if __name__ == "__main__":
    unittest.main()
