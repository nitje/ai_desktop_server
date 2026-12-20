import tempfile
import unittest
import errno
import json
from pathlib import Path
from unittest.mock import patch

import fan_control


def group(fans, sensor="cpu", mode="threshold"):
    result = {"name": "Gehause", "sensor": sensor, "mode": mode, "fans": fans}
    if mode == "threshold":
        result.update(low_temp=45, low_percent=50, low_seconds=0,
                      high_temp=70, high_percent=90, high_seconds=0)
    else:
        result["points"] = [{"temp": 40, "percent": 50}, {"temp": 80, "percent": 100}]
    return result


class FanControlTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        root_patch = patch.object(fan_control, "HWMON_ROOT", self.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)
        self.chip = self.add_chip("hwmon0", "nct6775")
        self.add_chip("hwmon1", "amdgpu")
        self.add_chip("hwmon2", "corsairpsu")
        self.fan = fan_control.discover_fans()[0]
        self.config_file = self.root / "fan_settings.json"

    def add_chip(self, directory, name):
        chip = self.root / directory
        chip.mkdir()
        (chip / "name").write_text(name, encoding="utf-8")
        (chip / "pwm1").write_text("180", encoding="ascii")
        (chip / "pwm1_enable").write_text("2", encoding="ascii")
        (chip / "fan1_input").write_text("900", encoding="ascii")
        return chip

    def test_discovery_excludes_gpu_and_shows_rpm(self):
        fans = fan_control.discover_fans()
        self.assertEqual(len(fans), 1)
        self.assertEqual(fans[0]["name"], "nct6775")
        self.assertEqual(fans[0]["channel"], 1)
        self.assertEqual(fans[0]["rpm"], 900)

    def test_read_only_pwm_attribute_is_not_selectable(self):
        enable = self.chip / "pwm1_enable"
        enable.chmod(0o444)
        try:
            fan = fan_control.discover_fans()[0]
            self.assertFalse(fan_control.public_fan(fan)["selectable"])
        finally:
            enable.chmod(0o644)

    def test_tachometer_without_pwm_is_visible_but_not_selectable(self):
        chip = self.root / "hwmon3"
        chip.mkdir()
        (chip / "name").write_text("board-monitor", encoding="utf-8")
        (chip / "fan2_input").write_text("1150", encoding="ascii")
        fan = next(fan for fan in fan_control.discover_fans() if fan["name"] == "board-monitor")
        self.assertEqual(fan["rpm"], 1150)
        self.assertFalse(fan_control.public_fan(fan)["selectable"])
        with self.assertRaises(ValueError):
            fan_control.normalize_config({"enabled": True, "groups": [group([fan["id"]])]}, [fan])

    def test_fault_is_status_information_not_api_error(self):
        controller = fan_control.FanController(self.config_file, lambda sensor: 42)
        controller.fault = "Sensor fehlt"
        status = controller.status()
        self.assertEqual(status["fault"], "Sensor fehlt")
        self.assertNotIn("error", status)

    def test_rejects_duplicate_fan_and_unsafe_speed(self):
        fan_id = self.fan["id"]
        with self.assertRaises(ValueError):
            fan_control.normalize_config({"enabled": True, "groups": [group([fan_id]), group([fan_id])]}, [self.fan])
        unsafe = group([fan_id])
        unsafe["low_percent"] = 20
        with self.assertRaises(ValueError):
            fan_control.normalize_config({"enabled": True, "groups": [unsafe]}, [self.fan])

    def test_curve_interpolation(self):
        points = [{"temp": 40, "percent": 50}, {"temp": 80, "percent": 100}]
        self.assertEqual(fan_control.curve_target(points, 60), 75)

    def test_restart_can_restore_original_automatic_mode(self):
        controller = fan_control.FanController(self.config_file, lambda sensor: 42)
        controller.save({"enabled": True, "groups": [group([self.fan["id"]])]})
        controller.tick()
        self.assertEqual((self.chip / "pwm1_enable").read_text().strip(), "1")

        restarted = fan_control.FanController(self.config_file, lambda sensor: 42)
        restarted.restore()
        self.assertEqual((self.chip / "pwm1_enable").read_text().strip(), "2")

    def test_saved_control_runs_without_browser_requests(self):
        controller = fan_control.FanController(self.config_file, lambda sensor: 72)
        controller.save({"enabled": True, "groups": [group([self.fan["id"]])]})
        restarted = fan_control.FanController(self.config_file, lambda sensor: 72)
        self.assertTrue(restarted.config["enabled"])
        with patch.object(restarted.stop_event, "wait", side_effect=[False, True]):
            restarted.loop()
        self.assertEqual((self.chip / "pwm1_enable").read_text().strip(), "1")
        restarted.stop()
        self.assertEqual((self.chip / "pwm1_enable").read_text().strip(), "2")

    def test_critical_temperature_sets_full_speed_immediately(self):
        controller = fan_control.FanController(self.config_file, lambda sensor: 91)
        controller.save({"enabled": True, "groups": [group([self.fan["id"]])]})
        controller.tick()
        self.assertEqual((self.chip / "pwm1").read_text().strip(), "255")
        controller.restore()

    def test_sensor_loss_restores_automatic_mode(self):
        controller = fan_control.FanController(self.config_file, lambda sensor: 42)
        controller.save({"enabled": True, "groups": [group([self.fan["id"]])]})
        controller.tick()
        controller.read_temperature = lambda sensor: None

        class OneCycle:
            calls = 0

            def wait(self, seconds):
                self.calls += 1
                return self.calls > 1

        controller.stop_event = OneCycle()
        controller.loop()
        self.assertIn("Temperaturquelle", controller.fault)
        self.assertEqual((self.chip / "pwm1_enable").read_text().strip(), "2")

    def test_sensor_can_be_late_at_boot_without_taking_over_fans(self):
        controller = fan_control.FanController(self.config_file, lambda sensor: None)
        controller.save({"enabled": True, "groups": [group([self.fan["id"]], sensor="gpu")]})
        controller.tick()
        self.assertEqual((self.chip / "pwm1_enable").read_text().strip(), "2")
        controller.startup_deadline = 0
        with self.assertRaisesRegex(RuntimeError, "Temperaturquelle"):
            controller.tick()

    def test_missing_fan_can_be_kept_in_disabled_configuration(self):
        fan_id = self.fan["id"]
        controller = fan_control.FanController(self.config_file, lambda sensor: 42)
        controller.save({"enabled": True, "groups": [group([fan_id])]})
        with patch.object(fan_control, "discover_fans", return_value=[]):
            status = controller.save({"enabled": False, "groups": [group([fan_id])]})
        self.assertFalse(status["config"]["enabled"])
        self.assertEqual(status["config"]["groups"][0]["fans"], [fan_id])

    def test_missing_saved_fan_is_disabled_on_restart(self):
        fan_id = self.fan["id"]
        controller = fan_control.FanController(self.config_file, lambda sensor: 42)
        controller.save({"enabled": True, "groups": [group([fan_id])]})
        with patch.object(fan_control, "discover_fans", return_value=[]):
            restarted = fan_control.FanController(self.config_file, lambda sensor: 42)
        self.assertFalse(restarted.config["enabled"])
        self.assertIn("deaktiviert", restarted.fault)

    def test_restore_does_not_write_to_already_automatic_fan(self):
        fan_id = self.fan["id"]
        controller = fan_control.FanController(self.config_file, lambda sensor: 42)
        controller.save({"enabled": True, "groups": [group([fan_id])]})
        with patch.object(Path, "write_text", side_effect=AssertionError("unexpected sysfs write")):
            self.assertEqual(controller.restore(), [])

    def test_manual_mode_is_set_before_pwm_and_restore_only_changes_mode(self):
        (self.chip / "pwm1_enable").write_text("5", encoding="ascii")
        controller = fan_control.FanController(self.config_file, lambda sensor: 42)
        controller.save({"enabled": True, "groups": [group([self.fan["id"]])]})
        original_write = Path.write_text
        writes = []

        def capture_write(path, data, *args, **kwargs):
            if path.name.startswith("pwm1"):
                writes.append((path.name, data.strip()))
            return original_write(path, data, *args, **kwargs)

        with patch.object(Path, "write_text", capture_write):
            controller.tick()
            controller.restore()
        self.assertEqual(writes[0], ("pwm1_enable", "5"))
        self.assertEqual(writes[1], ("pwm1_enable", "1"))
        self.assertEqual(writes[2], ("pwm1", "255"))
        self.assertEqual(writes[-1], ("pwm1_enable", "5"))
        self.assertEqual(len([name for name, _ in writes if name == "pwm1"]), 2)

    def test_busy_pwm_reports_path_and_restores_automatic_mode(self):
        (self.chip / "pwm1_enable").write_text("5", encoding="ascii")
        controller = fan_control.FanController(self.config_file, lambda sensor: 42)
        controller.save({"enabled": True, "groups": [group([self.fan["id"]])]})
        original_write = Path.write_text

        def busy_pwm(path, data, *args, **kwargs):
            if path.name == "pwm1":
                raise OSError(errno.EBUSY, "Device or resource busy")
            return original_write(path, data, *args, **kwargs)

        with patch.object(Path, "write_text", busy_pwm):
            with self.assertRaises(OSError) as raised:
                controller.tick()
            controller.restore()
        self.assertIn("pwm1", str(raised.exception))
        self.assertIn("nct6775", str(raised.exception))
        self.assertEqual((self.chip / "pwm1_enable").read_text().strip(), "5")

    def test_invalid_smart_fan_curve_is_rejected_before_manual_mode(self):
        (self.chip / "pwm1_enable").write_text("5", encoding="ascii")
        controller = fan_control.FanController(self.config_file, lambda sensor: 42)
        original_write = Path.write_text

        def reject_auto_mode(path, data, *args, **kwargs):
            if path.name == "pwm1_enable" and data.strip() == "5":
                raise OSError(errno.EINVAL, "Invalid argument")
            return original_write(path, data, *args, **kwargs)

        with patch.object(Path, "write_text", reject_auto_mode):
            with self.assertRaisesRegex(RuntimeError, "Smart-Fan-IV-Kurve"):
                controller.save({"enabled": True, "groups": [group([self.fan["id"]])]})
        self.assertEqual((self.chip / "pwm1_enable").read_text().strip(), "5")
        self.assertFalse(self.config_file.exists())

    def test_nct6798_repairs_only_falling_critical_point_before_takeover(self):
        (self.chip / "name").write_text("nct6798", encoding="ascii")
        (self.chip / "pwm1_enable").write_text("5", encoding="ascii")
        for number, (temp, pwm) in enumerate(((30000, 51), (40000, 178), (70000, 255),
                                               (100000, 255), (125000, 62)), 1):
            (self.chip / f"pwm1_auto_point{number}_temp").write_text(str(temp), encoding="ascii")
            (self.chip / f"pwm1_auto_point{number}_pwm").write_text(str(pwm), encoding="ascii")
        fan = fan_control.discover_fans()[0]
        controller = fan_control.FanController(self.config_file, lambda sensor: 42)
        controller.save({"enabled": True, "groups": [group([fan["id"]])]})
        self.assertEqual((self.chip / "pwm1_auto_point5_pwm").read_text().strip(), "255")
        self.assertEqual((self.chip / "pwm1_enable").read_text().strip(), "5")
        controller.tick()
        self.assertEqual((self.chip / "pwm1_enable").read_text().strip(), "1")
        controller.restore()
        self.assertEqual((self.chip / "pwm1_enable").read_text().strip(), "5")

    def test_nct6798_does_not_repair_other_curve_errors(self):
        (self.chip / "name").write_text("nct6798", encoding="ascii")
        (self.chip / "pwm1_enable").write_text("5", encoding="ascii")
        for number, (temp, pwm) in enumerate(((30000, 51), (40000, 178), (70000, 120),
                                               (100000, 255), (125000, 62)), 1):
            (self.chip / f"pwm1_auto_point{number}_temp").write_text(str(temp), encoding="ascii")
            (self.chip / f"pwm1_auto_point{number}_pwm").write_text(str(pwm), encoding="ascii")
        fan = fan_control.discover_fans()[0]
        controller = fan_control.FanController(self.config_file, lambda sensor: 42)
        with self.assertRaisesRegex(RuntimeError, "Punkt 3: PWM 120 < 178"):
            controller.save({"enabled": True, "groups": [group([fan["id"]])]})
        self.assertEqual((self.chip / "pwm1_auto_point5_pwm").read_text().strip(), "62")
        self.assertEqual((self.chip / "pwm1_enable").read_text().strip(), "5")
        self.assertFalse(self.config_file.exists())

    def test_nct6798_repairs_critical_point_before_restoring_manual_fan(self):
        (self.chip / "name").write_text("nct6798", encoding="ascii")
        (self.chip / "pwm1_enable").write_text("5", encoding="ascii")
        for number, (temp, pwm) in enumerate(((30000, 51), (40000, 178), (70000, 255),
                                               (100000, 255), (125000, 255)), 1):
            (self.chip / f"pwm1_auto_point{number}_temp").write_text(str(temp), encoding="ascii")
            (self.chip / f"pwm1_auto_point{number}_pwm").write_text(str(pwm), encoding="ascii")
        fan = fan_control.discover_fans()[0]
        controller = fan_control.FanController(self.config_file, lambda sensor: 42)
        controller.save({"enabled": True, "groups": [group([fan["id"]])]})
        controller.tick()
        (self.chip / "pwm1_auto_point5_pwm").write_text("62", encoding="ascii")
        self.assertEqual(controller.restore(), [])
        self.assertEqual((self.chip / "pwm1_auto_point5_pwm").read_text().strip(), "255")
        self.assertEqual((self.chip / "pwm1_enable").read_text().strip(), "5")
        self.assertEqual((self.chip / "pwm1").read_text().strip(), "255")

    def test_control_can_be_disabled_when_smart_fan_restore_fails(self):
        (self.chip / "pwm1_enable").write_text("5", encoding="ascii")
        controller = fan_control.FanController(self.config_file, lambda sensor: 42)
        controller.save({"enabled": True, "groups": [group([self.fan["id"]])]})
        (self.chip / "pwm1_enable").write_text("0", encoding="ascii")
        original_write = Path.write_text

        def reject_auto_mode(path, data, *args, **kwargs):
            if path.name == "pwm1_enable" and data.strip() == "5":
                raise OSError(errno.EINVAL, "Invalid argument")
            return original_write(path, data, *args, **kwargs)

        with patch.object(Path, "write_text", reject_auto_mode):
            status = controller.save({"enabled": False, "groups": [group([self.fan["id"]])]})
        self.assertFalse(status["config"]["enabled"])
        self.assertIn("Smart-Fan-IV-Kurve", status["fault"])
        self.assertEqual((self.chip / "pwm1_enable").read_text().strip(), "0")
        self.assertFalse(json.loads(self.config_file.read_text())["enabled"])


if __name__ == "__main__":
    unittest.main()
