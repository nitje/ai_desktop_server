import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import server


class CpuTemperatureTests(unittest.TestCase):
    def setUp(self):
        self.thermal_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.thermal_dir.cleanup)
        thermal_patch = patch.object(server, "THERMAL_CLASS_DIR", Path(self.thermal_dir.name))
        thermal_patch.start()
        self.addCleanup(thermal_patch.stop)

    def add_zone(self, number, sensor_type, temperature=None):
        zone = Path(self.thermal_dir.name) / f"thermal_zone{number}"
        zone.mkdir()
        (zone / "type").write_text(sensor_type, encoding="utf-8")
        if temperature is not None:
            (zone / "temp").write_text(str(temperature), encoding="utf-8")

    def test_auto_prefers_cpu_sensor_and_skips_unreadable_zones(self):
        self.add_zone(0, "acpitz", 27800)
        self.add_zone(1, "iwlwifi_1")
        self.add_zone(2, "x86_pkg_temp", 43000)

        result = server.cpu_temperature_status()

        self.assertEqual(result["source"], "thermal_zone2")
        self.assertEqual(result["temp"], 43.0)
        self.assertEqual([zone["id"] for zone in result["zones"]], ["thermal_zone0", "thermal_zone2"])

    def test_explicit_source_and_missing_source(self):
        self.add_zone(0, "acpitz", 27800)
        self.add_zone(2, "x86_pkg_temp", 43000)

        self.assertEqual(server.cpu_temperature_status("thermal_zone0")["temp"], 27.8)
        missing = server.cpu_temperature_status("thermal_zone9")
        self.assertFalse(missing["available"])
        self.assertIsNone(missing["temp"])

    def test_auto_does_not_treat_wifi_sensor_as_cpu(self):
        self.add_zone(1, "iwlwifi_1", 49000)
        result = server.cpu_temperature_status()
        self.assertFalse(result["available"])
        self.assertEqual(len(result["zones"]), 1)

    def test_settings_validate_and_keep_cpu_selection(self):
        settings = server.normalize_ui_settings({"view": {"cpuTempUnit": "F", "cpuTempSource": "thermal_zone2"}})
        self.assertEqual(settings["view"]["cpuTempUnit"], "F")
        self.assertEqual(settings["view"]["cpuTempSource"], "thermal_zone2")
        invalid = server.normalize_ui_settings({"view": {"cpuTempUnit": "K", "cpuTempSource": "../../temp"}})
        self.assertEqual(invalid["view"]["cpuTempUnit"], "C")
        self.assertEqual(invalid["view"]["cpuTempSource"], "auto")

    def test_selected_sensor_and_unit_survive_reload(self):
        with patch.object(server, "BASE_DIR", Path(self.thermal_dir.name)), patch.object(
            server, "UI_SETTINGS_FILE", Path(self.thermal_dir.name) / "ui_settings.json"
        ):
            server.save_ui_settings({"view": {"cpuTempUnit": "F", "cpuTempSource": "thermal_zone2"}})
            saved = server.load_ui_settings()
        self.assertEqual(saved["view"]["cpuTempUnit"], "F")
        self.assertEqual(saved["view"]["cpuTempSource"], "thermal_zone2")

    def test_system_metrics_uses_saved_source(self):
        self.add_zone(0, "acpitz", 27800)
        self.add_zone(2, "x86_pkg_temp", 43000)
        with patch.object(server, "load_ui_settings", return_value={"view": {"cpuTempSource": "thermal_zone0"}}), patch.object(
            server, "gpu_status", return_value={}
        ), patch.object(server, "cpu_percent", return_value=0), patch.object(
            server, "memory_status", return_value={}
        ), patch.object(server, "disk_status", return_value=[]):
            metrics = server.system_metrics()
        self.assertEqual(metrics["cpu_temp"]["source"], "thermal_zone0")
        self.assertEqual(metrics["cpu_temp"]["temp"], 27.8)


if __name__ == "__main__":
    unittest.main()
