"""Opt-in Corsair PSU fan control with a persisted hardware-mode rollback marker."""

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path


PSU_IO_LOCK = threading.RLock()


DEFAULT_CONFIG = {
    "enabled": False,
    "mode": "threshold",
    "low_temp": 35,
    "low_seconds": 10,
    "low_percent": 0,
    "high_temp": 45,
    "high_seconds": 20,
    "high_percent": 90,
    "points": [
        {"temp": 35, "percent": 0},
        {"temp": 45, "percent": 90},
        {"temp": 60, "percent": 100},
    ],
}


def integer(value, label):
    if isinstance(value, bool):
        raise ValueError(f"{label} muss eine ganze Zahl sein")
    try:
        result = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} muss eine ganze Zahl sein") from None
    if str(value).strip() != str(result):
        raise ValueError(f"{label} muss eine ganze Zahl sein")
    return result


def valid_percent(value):
    return value == 0 or 30 <= value <= 100


def normalize_config(data):
    if not isinstance(data, dict):
        raise ValueError("Ungueltige PSU-Luefterkonfiguration")
    config = dict(DEFAULT_CONFIG)
    config.update(data)
    if type(config["enabled"]) is not bool or config["mode"] not in ("threshold", "curve"):
        raise ValueError("PSU-Regelung oder Modus ungueltig")
    for key in ("low_temp", "low_seconds", "low_percent", "high_temp", "high_seconds", "high_percent"):
        config[key] = integer(config[key], key)
    if not (20 <= config["low_temp"] < config["high_temp"] <= 65):
        raise ValueError("PSU-Temperaturgrenzen muessen zwischen 20 und 65 C liegen")
    if not (0 <= config["low_seconds"] <= 300 and 0 <= config["high_seconds"] <= 300):
        raise ValueError("PSU-Haltezeit muss zwischen 0 und 300 Sekunden liegen")
    if not (valid_percent(config["low_percent"]) and 30 <= config["high_percent"] <= 100
            and config["low_percent"] <= config["high_percent"]):
        raise ValueError("PSU-Softwaremodus erlaubt 30-100%; 0 bedeutet Hardware-Automatik")
    points = config["points"]
    if not isinstance(points, list) or not 2 <= len(points) <= 6:
        raise ValueError("PSU-Kurve braucht 2 bis 6 Punkte")
    clean_points = []
    for point in points:
        if not isinstance(point, dict):
            raise ValueError("Ungueltiger PSU-Kurvenpunkt")
        temp = integer(point.get("temp"), "Kurventemperatur")
        percent = integer(point.get("percent"), "Kurvenprozent")
        if not (20 <= temp <= 65 and valid_percent(percent)):
            raise ValueError("PSU-Kurve: 20-65 C und 0 oder 30-100% erlaubt")
        if clean_points and (temp <= clean_points[-1]["temp"] or percent < clean_points[-1]["percent"]):
            raise ValueError("PSU-Kurve muss mit der Temperatur ansteigen")
        clean_points.append({"temp": temp, "percent": percent})
    if clean_points[-1]["percent"] == 0:
        raise ValueError("Letzter PSU-Kurvenpunkt muss den Luefter einschalten")
    config["points"] = clean_points
    return {key: config[key] for key in DEFAULT_CONFIG}


def curve_target(points, temp):
    if temp <= points[0]["temp"]:
        return points[0]["percent"]
    for left, right in zip(points, points[1:]):
        if temp <= right["temp"]:
            fraction = (temp - left["temp"]) / (right["temp"] - left["temp"])
            target = round(left["percent"] + fraction * (right["percent"] - left["percent"]))
            return max(30, target) if target else 0
    return points[-1]["percent"]


class PsuFanController:
    def __init__(self, config_file, marker_file, read_metrics, now=time.monotonic):
        self.config_file = Path(config_file)
        self.marker_file = Path(marker_file)
        self.read_metrics = read_metrics
        self.now = now
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.config = self.load()
        self.active_percent = None
        self.target_percent = 0
        self.candidate = None
        self.candidate_since = self.now()
        self.fault = ""
        self.next_restore_retry = 0

    def load(self):
        try:
            return normalize_config(json.loads(self.config_file.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return dict(DEFAULT_CONFIG)

    def status(self):
        with self.lock:
            return {
                "config": self.config,
                "active": self.marker_file.exists(),
                "target_percent": self.target_percent,
                "fault": self.fault,
            }

    def command(self, *args, json_output=False):
        executable = shutil.which("liquidctl")
        if not executable:
            raise RuntimeError("liquidctl fehlt; PSU-Automatik kann nicht wiederhergestellt werden")
        env = os.environ.copy()
        env["LANG"] = "C"
        env["LC_ALL"] = "C"
        try:
            with PSU_IO_LOCK:
                proc = subprocess.run([executable, *args], text=True, capture_output=True, timeout=12, env=env)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"liquidctl konnte nicht ausgefuehrt werden: {exc}") from exc
        if proc.returncode:
            raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or "liquidctl fehlgeschlagen")
        if json_output:
            try:
                return json.loads(proc.stdout)
            except ValueError as exc:
                raise RuntimeError("liquidctl liefert ungueltiges JSON") from exc
        return proc.stdout

    def select_device(self):
        devices = self.command("list", "--json", json_output=True)
        if not isinstance(devices, list):
            raise RuntimeError("liquidctl-Geraeteliste ungueltig")
        matches = [device for device in devices if isinstance(device, dict)
                   and device.get("vendor_id") == 0x1B1C and device.get("driver") == "CorsairHidPsu"
                   and isinstance(device.get("description"), str)]
        if len(matches) != 1:
            raise RuntimeError("Genau ein unterstuetztes Corsair-Netzteil muss erkannt sein")
        return matches[0]["description"]

    def device_modes(self, match):
        result = self.command("--direct-access", "--match", match, "status", "--json", json_output=True)
        if not isinstance(result, list) or len(result) != 1 or not isinstance(result[0], dict):
            raise RuntimeError("PSU-Status ist nicht eindeutig")
        values = {item.get("key"): item.get("value") for item in result[0].get("status", [])
                  if isinstance(item, dict)}
        return values.get("Fan control mode"), values.get("+12V OCP mode")

    def marker(self):
        try:
            data = json.loads(self.marker_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"PSU-Ruecksetzmarker unlesbar: {exc}") from exc
        if (not isinstance(data, dict) or not isinstance(data.get("match"), str)
                or data.get("ocp") not in ("Multi rail", "Single rail")):
            raise RuntimeError("PSU-Ruecksetzmarker ungueltig")
        return data

    def write_marker(self, match, ocp):
        self.marker_file.parent.mkdir(parents=True, exist_ok=True)
        temp_file = self.marker_file.with_suffix(".tmp")
        temp_file.write_text(json.dumps({"match": match, "ocp": ocp}), encoding="utf-8")
        os.chmod(temp_file, 0o600)
        os.replace(temp_file, self.marker_file)

    def restore(self):
        with self.lock:
            marker = self.marker()
            if not marker:
                self.active_percent = None
                return
            args = ["--direct-access", "--match", marker["match"], "initialize"]
            if marker["ocp"] == "Single rail":
                args.append("--single-12v-ocp")
            self.command(*args)
            fan_mode, ocp_mode = self.device_modes(marker["match"])
            if fan_mode != "Hardware" or ocp_mode != marker["ocp"]:
                raise RuntimeError("PSU-Automatik/OCP nach initialize nicht bestaetigt")
            self.marker_file.unlink()
            self.active_percent = None
            self.target_percent = 0

    def set_percent(self, percent):
        marker = self.marker()
        first = marker is None
        if first:
            match = self.select_device()
            fan_mode, ocp_mode = self.device_modes(match)
            if fan_mode != "Hardware" or ocp_mode not in ("Multi rail", "Single rail"):
                raise RuntimeError("PSU steht nicht in bekannter Hardware-Automatik/OCP-Konfiguration")
            self.write_marker(match, ocp_mode)
            marker = {"match": match, "ocp": ocp_mode}
        self.command("--direct-access", "--match", marker["match"], "set", "fan", "speed", str(percent))
        if first:
            fan_mode, ocp_mode = self.device_modes(marker["match"])
            if fan_mode != "Software" or ocp_mode != marker["ocp"]:
                raise RuntimeError("PSU-Softwaremodus/OCP nach Setzen nicht bestaetigt")
        self.active_percent = percent

    def desired_percent(self, metrics, now):
        case_temp = metrics.get("case_temp")
        if case_temp is None or case_temp < -10:
            raise RuntimeError("PSU-Gehaeusetemperatur nicht verfuegbar")
        if case_temp >= 70:
            return 100
        if self.config["mode"] == "curve":
            target = curve_target(self.config["points"], case_temp)
            if target == 0 and self.target_percent:
                if self.candidate != "curve_hardware":
                    self.candidate = "curve_hardware"
                    self.candidate_since = now
                if now - self.candidate_since < self.config["low_seconds"]:
                    return self.target_percent
            else:
                self.candidate = None
            return target
        candidate = "high" if case_temp >= self.config["high_temp"] else (
            "low" if case_temp <= self.config["low_temp"] else None
        )
        if candidate != self.candidate:
            self.candidate = candidate
            self.candidate_since = now
        if candidate and now - self.candidate_since >= self.config[f"{candidate}_seconds"]:
            return self.config[f"{candidate}_percent"]
        return self.target_percent

    def tick(self):
        with self.lock:
            if not self.config["enabled"] or self.fault:
                return
            metrics = self.read_metrics()
            if not metrics or not metrics.get("available"):
                raise RuntimeError("Corsair-Netzteil nicht erreichbar")
            target = self.desired_percent(metrics, self.now())
            if target == self.target_percent:
                return
            if target == 0:
                self.restore()
            elif target != self.active_percent:
                self.set_percent(target)
            self.target_percent = target

    def save(self, data):
        with self.lock:
            config = normalize_config(data)
            if config["enabled"]:
                metrics = self.read_metrics()
                if not metrics or not metrics.get("available") or metrics.get("case_temp") is None:
                    raise RuntimeError("Corsair-Netzteil/Temperatur nicht verfuegbar")
                if self.fault and self.marker_file.exists():
                    self.restore()
                if not self.marker_file.exists():
                    match = self.select_device()
                    fan_mode, ocp_mode = self.device_modes(match)
                    if fan_mode != "Hardware" or ocp_mode not in ("Multi rail", "Single rail"):
                        raise RuntimeError("PSU muss vor Aktivierung in Hardware-Automatik stehen")
            elif self.marker_file.exists():
                self.restore()
            self.config_file.parent.mkdir(parents=True, exist_ok=True)
            temp_file = self.config_file.with_suffix(".tmp")
            temp_file.write_text(json.dumps(config, indent=2), encoding="utf-8")
            os.chmod(temp_file, 0o600)
            os.replace(temp_file, self.config_file)
            self.config = config
            self.target_percent = self.active_percent or 0
            self.candidate = None
            self.candidate_since = self.now()
            self.fault = ""
            return self.status()

    def loop(self):
        while not self.stop_event.wait(2):
            try:
                with self.lock:
                    if self.fault:
                        if self.now() >= self.next_restore_retry:
                            if self.marker_file.exists():
                                self.restore()
                            self.fault = ""
                            self.candidate = None
                            self.candidate_since = self.now()
                            self.target_percent = 0
                        continue
                self.tick()
            except Exception as exc:
                with self.lock:
                    self.fault = str(exc)
                    try:
                        self.restore()
                    except Exception as restore_exc:
                        self.fault += f"; Automatik konnte nicht wiederhergestellt werden: {restore_exc}"
                    self.next_restore_retry = self.now() + 15
                    print(f"PSU-Luefterregelung: {self.fault}", flush=True)

    def start(self):
        try:
            self.restore()
        except Exception as exc:
            self.fault = f"PSU-Automatik beim Start nicht wiederhergestellt: {exc}"
            self.next_restore_retry = self.now() + 15
            print(self.fault, flush=True)
        threading.Thread(target=self.loop, daemon=True, name="psu-fan-controller").start()

    def stop(self):
        self.stop_event.set()
        self.restore()
