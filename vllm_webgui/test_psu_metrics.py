import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import server


class PsuMetricsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.chip = self.root / "hwmon7"
        self.chip.mkdir()
        (self.chip / "name").write_text("corsairpsu", encoding="ascii")
        (self.chip / "temp1_input").write_text("48000", encoding="ascii")
        (self.chip / "temp2_input").write_text("49250", encoding="ascii")
        (self.chip / "fan1_input").write_text("0", encoding="ascii")
        (self.chip / "pwm1").write_text("69", encoding="ascii")
        (self.chip / "power1_input").write_text("78000000", encoding="ascii")
        root_patch = patch.object(server, "PSU_HWMON_ROOT", self.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)

    def test_reads_corsair_psu_without_changing_fan_control(self):
        with patch.object(server.shutil, "which", return_value="/usr/bin/liquidctl"):
            result = server.psu_status()
        self.assertEqual(result["case_temp"], 49.2)
        self.assertEqual(result["vrm_temp"], 48.0)
        self.assertEqual(result["fan_rpm"], 0)
        self.assertEqual(result["pwm_percent"], 27)
        self.assertEqual(result["power_w"], 78.0)
        self.assertIsNone(result["rated_power_w"])

    def test_reads_optional_rated_power(self):
        (self.chip / "power1_rated_max").write_text("1500000000", encoding="ascii")
        with patch.object(server.shutil, "which", return_value="/usr/bin/liquidctl"):
            result = server.psu_status()
        self.assertEqual(result["rated_power_w"], 1500.0)

    def test_hidden_without_liquidctl(self):
        with patch.object(server.shutil, "which", return_value=None):
            self.assertIsNone(server.psu_status())

    def test_missing_sensor_is_reported_without_failing_system_status(self):
        (self.chip / "temp2_input").unlink()
        (self.chip / "power1_input").unlink()
        with patch.object(server.shutil, "which", return_value="/usr/bin/liquidctl"):
            result = server.psu_status()
        self.assertTrue(result["available"])
        self.assertIsNone(result["case_temp"])
        self.assertEqual(result["fan_rpm"], 0)
        self.assertIsNone(result["power_w"])

    def test_system_metrics_includes_psu_when_available(self):
        with patch.object(server.shutil, "which", return_value="/usr/bin/liquidctl"), patch.object(
            server, "load_ui_settings", return_value={"view": {"cpuTempSource": "auto"}}
        ), patch.object(server, "gpu_status", return_value={}), patch.object(
            server, "cpu_percent", return_value=0
        ), patch.object(server, "memory_status", return_value={}), patch.object(
            server, "cpu_temperature_status", return_value={}
        ), patch.object(server, "disk_status", return_value=[]), patch.object(
            server.psu_power_history, "effective_rating", return_value=1500
        ):
            metrics = server.system_metrics()
        self.assertEqual(metrics["psu"]["fan_rpm"], 0)
        self.assertEqual(metrics["psu"]["case_temp"], 49.2)
        self.assertEqual(metrics["psu"]["power_w"], 78.0)
        self.assertEqual(metrics["psu"]["rated_power_w"], 1500)
        self.assertIn("config", metrics["psu_control"])


if __name__ == "__main__":
    unittest.main()
