import json
import tempfile
import threading
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

import psu_control
import server


class PsuControlTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.config_file = root / "psu_fan_settings.json"
        self.marker_file = root / "psu_fan_active.json"
        self.clock = [0.0]
        self.metrics = {"available": True, "case_temp": 50.0, "vrm_temp": 48.0}
        self.mode = "Hardware"
        self.ocp = "Multi rail"
        self.commands = []
        self.controller = psu_control.PsuFanController(
            self.config_file, self.marker_file, lambda: self.metrics, lambda: self.clock[0]
        )
        command_patch = patch.object(self.controller, "command", side_effect=self.command)
        command_patch.start()
        self.addCleanup(command_patch.stop)

    def command(self, *args, json_output=False):
        self.commands.append(args)
        if args == ("list", "--json"):
            return [{"vendor_id": 0x1B1C, "driver": "CorsairHidPsu", "description": "Corsair HX1500i"}]
        if "status" in args:
            return [{"status": [
                {"key": "Fan control mode", "value": self.mode},
                {"key": "+12V OCP mode", "value": self.ocp},
            ]}]
        if "set" in args:
            self.mode = "Software"
            return ""
        if "initialize" in args:
            self.mode = "Hardware"
            self.ocp = "Single rail" if "--single-12v-ocp" in args else "Multi rail"
            return ""
        raise AssertionError(args)

    def enable(self):
        self.controller.save({**psu_control.DEFAULT_CONFIG, "enabled": True})

    def test_threshold_uses_hardware_for_zero_and_waits_for_both_holds(self):
        self.enable()
        self.controller.tick()
        self.clock[0] = 19
        self.controller.tick()
        self.assertEqual(self.mode, "Hardware")
        self.clock[0] = 20
        self.controller.tick()
        self.assertEqual(self.mode, "Software")
        self.assertEqual(self.controller.active_percent, 90)
        self.assertTrue(self.marker_file.exists())
        self.metrics["case_temp"] = 30
        self.clock[0] = 21
        self.controller.tick()
        self.clock[0] = 30
        self.controller.tick()
        self.assertEqual(self.mode, "Software")
        self.clock[0] = 31
        self.controller.tick()
        self.assertEqual(self.mode, "Hardware")
        self.assertEqual(self.ocp, "Multi rail")
        self.assertFalse(self.marker_file.exists())
        self.assertIsNone(self.controller.active_percent)

    def test_restart_restores_original_single_rail_mode(self):
        self.ocp = "Single rail"
        self.enable()
        self.controller.tick()
        self.clock[0] = 20
        self.controller.tick()
        restarted = psu_control.PsuFanController(
            self.config_file, self.marker_file, lambda: self.metrics, lambda: self.clock[0]
        )
        with patch.object(restarted, "command", side_effect=self.command):
            restarted.restore()
        self.assertEqual(self.mode, "Hardware")
        self.assertEqual(self.ocp, "Single rail")
        self.assertFalse(self.marker_file.exists())
        self.assertIn("--single-12v-ocp", next(args for args in self.commands if "initialize" in args))

    def test_failed_restore_keeps_marker_for_retry(self):
        self.enable()
        self.controller.tick()
        self.clock[0] = 20
        self.controller.tick()

        def fail_initialize(*args, **kwargs):
            if "initialize" in args:
                raise RuntimeError("USB error")
            return self.command(*args, **kwargs)

        with patch.object(self.controller, "command", side_effect=fail_initialize):
            with self.assertRaisesRegex(RuntimeError, "USB error"):
                self.controller.restore()
        self.assertTrue(self.marker_file.exists())
        self.assertEqual(self.mode, "Software")

    def test_startup_restore_retry_clears_fault_after_success(self):
        self.enable()
        self.controller.tick()
        self.clock[0] = 20
        self.controller.tick()
        self.controller.fault = "PSU-Automatik beim Start nicht wiederhergestellt: USB conflict"
        self.controller.next_restore_retry = 15
        with patch.object(self.controller.stop_event, "wait", side_effect=[False, False, True]):
            self.controller.loop()
        self.assertEqual(self.mode, "Hardware")
        self.assertFalse(self.marker_file.exists())
        self.assertEqual(self.controller.fault, "")

    def test_transient_error_without_marker_is_retried(self):
        self.enable()
        self.metrics["case_temp"] = 70
        self.controller.fault = "USB conflict"
        self.controller.next_restore_retry = 15
        self.clock[0] = 20
        with patch.object(self.controller.stop_event, "wait", side_effect=[False, False, True]):
            self.controller.loop()
        self.assertEqual(self.controller.fault, "")
        self.assertEqual(self.mode, "Software")

    def test_liquidctl_command_uses_shared_psu_io_lock(self):
        entered = threading.Event()
        completed = threading.Event()
        invoked = threading.Event()

        def fake_run(*args, **kwargs):
            invoked.set()
            return CompletedProcess(args[0], 0, stdout="[]", stderr="")

        def worker():
            entered.set()
            psu_control.PsuFanController.command(self.controller, "list", "--json", json_output=True)
            completed.set()

        with patch.object(psu_control.shutil, "which", return_value="/usr/bin/liquidctl"), patch.object(
            psu_control.subprocess, "run", side_effect=fake_run
        ):
            with psu_control.PSU_IO_LOCK:
                thread = threading.Thread(target=worker)
                thread.start()
                self.assertTrue(entered.wait(2))
                self.assertFalse(completed.wait(0.05))
                self.assertFalse(invoked.is_set())
            thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertTrue(completed.is_set())
        self.assertTrue(invoked.is_set())

    def test_hwmon_psu_status_uses_shared_psu_io_lock(self):
        entered = threading.Event()
        completed = threading.Event()

        def worker():
            entered.set()
            server.psu_status()
            completed.set()

        with psu_control.PSU_IO_LOCK:
            thread = threading.Thread(target=worker)
            thread.start()
            self.assertTrue(entered.wait(2))
            self.assertFalse(completed.wait(0.05))
        thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertTrue(completed.is_set())

    def test_missing_temperature_never_takes_over_psu(self):
        self.enable()
        self.metrics["case_temp"] = None
        with self.assertRaisesRegex(RuntimeError, "Gehaeusetemperatur"):
            self.controller.tick()
        self.assertFalse(self.marker_file.exists())

    def test_critical_psu_case_temperature_uses_full_speed_immediately(self):
        self.enable()
        self.metrics["case_temp"] = 70
        self.controller.tick()
        self.assertEqual(self.controller.active_percent, 100)
        self.assertEqual(self.mode, "Software")

    def test_only_psu_case_temperature_selects_duty(self):
        self.enable()
        self.metrics["case_temp"] = 30
        self.metrics["vrm_temp"] = 90
        self.controller.tick()
        self.assertEqual(self.mode, "Hardware")

    def test_curve_rejects_sub_minimum_software_duty(self):
        with self.assertRaisesRegex(ValueError, "30-100"):
            psu_control.normalize_config({**psu_control.DEFAULT_CONFIG, "low_percent": 20})
        self.assertEqual(psu_control.curve_target([{"temp": 35, "percent": 0}, {"temp": 45, "percent": 90}], 36), 30)
        self.assertEqual(psu_control.curve_target([{"temp": 35, "percent": 0}, {"temp": 45, "percent": 90}], 35), 0)

    def test_disabling_restores_hardware_before_saving(self):
        self.enable()
        self.controller.tick()
        self.clock[0] = 20
        self.controller.tick()
        self.controller.save({**psu_control.DEFAULT_CONFIG, "enabled": False})
        self.assertEqual(self.mode, "Hardware")
        self.assertFalse(json.loads(self.config_file.read_text())["enabled"])

    def test_service_reset_attempts_psu_even_if_mainboard_reset_fails(self):
        with patch.object(server.sys, "argv", ["server.py", "--reset-fans"]), patch.object(
            server.fan_controller, "restore", side_effect=RuntimeError("mainboard error")
        ), patch.object(server.psu_fan_controller, "restore") as reset_psu:
            with self.assertRaisesRegex(RuntimeError, "mainboard error"):
                server.main()
        reset_psu.assert_called_once()


if __name__ == "__main__":
    unittest.main()
