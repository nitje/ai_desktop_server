import logging
import tempfile
import unittest
from logging.handlers import RotatingFileHandler
from pathlib import Path

from app.activity import reset_activity
from app.store import Store


class ResetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_stats_reset_is_persistent_and_does_not_change_config(self):
        store = Store(self.root)
        before = store.get_config()
        store.record_call(tokens=23)
        store.record_call(failed=True)
        self.assertEqual(store.reset_stats(), {"calls": 0, "tokens": 0, "errors": 0})
        restarted = Store(self.root)
        self.assertEqual(restarted.get_stats(), {"calls": 0, "tokens": 0, "errors": 0})
        self.assertEqual(restarted.get_config(), before)
        restarted.record_call(tokens=2)
        self.assertEqual(restarted.get_stats(), {"calls": 1, "tokens": 2, "errors": 0})

    def test_activity_reset_clears_current_and_rotated_logs(self):
        path = self.root / "manager.log"
        handler = RotatingFileHandler(path, maxBytes=60, backupCount=2)
        self.addCleanup(handler.close)
        handler.setFormatter(logging.Formatter("%(message)s"))
        for index in range(10):
            handler.emit(logging.LogRecord("test", logging.INFO, __file__, 1, f"entry-{index}-padding", (), None))
        self.assertTrue(path.with_name("manager.log.1").exists())
        reset_activity(handler)
        self.assertEqual(path.read_text(encoding="utf-8"), "")
        self.assertFalse(path.with_name("manager.log.1").exists())
        self.assertFalse(path.with_name("manager.log.2").exists())
        handler.emit(logging.LogRecord("test", logging.INFO, __file__, 1, "new-entry", (), None))
        self.assertIn("new-entry", path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
