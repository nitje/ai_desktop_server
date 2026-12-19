"""Capability-based hwmon fan control for non-GPU fans."""

import hashlib
import json
import errno
import os
import re
import threading
import time
from pathlib import Path


HWMON_ROOT = Path("/sys/class/hwmon")
FAN_FILE = re.compile(r"pwm([1-9][0-9]*)$")
FAN_INPUT_FILE = re.compile(r"fan([1-9][0-9]*)_input$")
GPU_DRIVERS = {"amdgpu", "nouveau", "nvidia", "i915", "xe", "radeon"}
NONSTANDARD_PWM_DRIVERS = {"pwm-fan", "dell_smm"}
DEFAULT_CONFIG = {"enabled": False, "groups": [], "auto_modes": {}}


def read_int(path, default=None):
    try:
        return int(path.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return default


def writable_attribute(path):
    try:
        return bool(path.stat().st_mode & 0o222) and os.access(path, os.W_OK)
    except OSError:
        return False


def write_fan_attribute(fan, attribute, value):
    path = fan[attribute]
    try:
        path.write_text(f"{value}\n", encoding="ascii")
    except OSError as exc:
        raise OSError(exc.errno, f"{fan['label']}: {path} auf {value} setzen: {exc.strerror or exc}") from exc


def check_smart_fan_curve(fan):
    if fan["name"] != "nct6798":
        return
    chip = fan["enable_path"].parent
    prefix = f"pwm{fan['channel']}_auto_point"
    points = []
    for number in range(1, 6):
        temp = read_int(chip / f"{prefix}{number}_temp")
        pwm = read_int(chip / f"{prefix}{number}_pwm")
        if temp is None or pwm is None:
            raise RuntimeError(f"{fan['label']}: Smart-Fan-IV-Punkt {number} nicht lesbar; kein Moduswechsel")
        points.append((temp, pwm))
    for number, (left, right) in enumerate(zip(points, points[1:]), 2):
        if right[0] < left[0]:
            raise RuntimeError(
                f"{fan['label']}: Smart-Fan-IV-Punkt {number}: Temperatur {right[0]} < {left[0]} mC; "
                "BIOS/UEFI-Kurve korrigieren; kein Moduswechsel"
            )
        if right[1] < left[1] and number != 5:
            raise RuntimeError(
                f"{fan['label']}: Smart-Fan-IV-Punkt {number}: PWM {right[1]} < {left[1]}; "
                "BIOS/UEFI-Kurve korrigieren; kein Moduswechsel"
            )
    if points[4][1] >= points[3][1]:
        return
    critical_path = chip / f"{prefix}5_pwm"
    if not writable_attribute(critical_path):
        raise RuntimeError(
            f"{fan['label']}: kritischer Smart-Fan-IV-Punkt 5 hat PWM {points[4][1]} statt mindestens "
            f"{points[3][1]}; {critical_path} nicht beschreibbar. BIOS/UEFI-Kurve korrigieren"
        )
    if fan["mode"] == 1:
        write_fan_attribute(fan, "pwm_path", fan["pwm_max"])
    try:
        critical_path.write_text("255\n", encoding="ascii")
    except OSError as exc:
        raise RuntimeError(f"{fan['label']}: kritischen Smart-Fan-IV-Punkt 5 nicht auf Vollgas korrigiert: {exc}") from exc
    if read_int(critical_path) != 255:
        raise RuntimeError(f"{fan['label']}: kritischer Smart-Fan-IV-Punkt 5 wurde nicht mit PWM 255 uebernommen")
    print(f"{fan['label']}: kritischen Smart-Fan-IV-Punkt 5 von {points[4][1]} auf PWM 255 korrigiert", flush=True)


def preflight_auto_mode(fan, auto_mode):
    if fan["mode"] != auto_mode:
        raise RuntimeError(f"{fan['label']}: Automatikmodus ist nicht mehr {auto_mode}; Kanal wird nicht uebernommen")
    if auto_mode == 5:
        check_smart_fan_curve(fan)
        try:
            write_fan_attribute(fan, "enable_path", auto_mode)
        except OSError as exc:
            raise RuntimeError(
                f"{exc}. Smart-Fan-IV-Kurve wird vom Treiber abgelehnt; "
                "BIOS/UEFI-Kurve pruefen und Kernel-Log lesen. "
                "Die WebGUI hat den Kanal nicht auf manuell umgestellt."
            ) from exc


def discover_fans():
    fans = []
    for chip in sorted(HWMON_ROOT.glob("hwmon*")):
        try:
            name = (chip / "name").read_text(encoding="utf-8").strip()
            device = (chip / "device").resolve() if (chip / "device").exists() else chip.resolve()
        except OSError:
            continue
        driver = name.lower()
        if (driver in GPU_DRIVERS | NONSTANDARD_PWM_DRIVERS
                or "psu" in driver or "/drm/" in str(device)
                or "/usb" in str(device)):
            continue
        pwm_numbers = set()
        for pwm_path in chip.glob("pwm[1-9]*"):
            match = FAN_FILE.fullmatch(pwm_path.name)
            if not match:
                continue
            number = match.group(1)
            enable_path = chip / f"pwm{number}_enable"
            if not enable_path.exists():
                continue
            mode = read_int(enable_path)
            maximum = read_int(chip / f"pwm{number}_max", 255)
            minimum = read_int(chip / f"pwm{number}_min", 0)
            if mode is None or maximum is None or minimum is None or maximum <= minimum:
                continue
            fan_id = hashlib.sha256(f"{name}|{device}|pwm{number}".encode()).hexdigest()[:20]
            label_path = chip / f"fan{number}_label"
            try:
                label = label_path.read_text(encoding="utf-8").strip() or f"PWM {number}"
            except OSError:
                label = f"PWM {number}"
            rpm = read_int(chip / f"fan{number}_input")
            pwm_numbers.add(number)
            fans.append({
                "id": fan_id,
                "channel": int(number),
                "name": name,
                "label": f"{name}: {label}",
                "rpm": rpm,
                "pwm_percent": round(100 * (read_int(pwm_path, 0) or 0) / maximum),
                "mode": mode,
                "writable": writable_attribute(pwm_path) and writable_attribute(enable_path),
                "pwm_path": pwm_path,
                "enable_path": enable_path,
                "pwm_min": minimum,
                "pwm_max": maximum,
            })
        for input_path in chip.glob("fan[1-9]*_input"):
            match = FAN_INPUT_FILE.fullmatch(input_path.name)
            if not match or match.group(1) in pwm_numbers:
                continue
            number = match.group(1)
            rpm = read_int(input_path)
            if rpm is None:
                continue
            label_path = chip / f"fan{number}_label"
            try:
                label = label_path.read_text(encoding="utf-8").strip() or f"Fan {number}"
            except OSError:
                label = f"Fan {number}"
            fan_id = hashlib.sha256(f"{name}|{device}|fan{number}".encode()).hexdigest()[:20]
            fans.append({
                "id": fan_id, "channel": int(number), "name": name, "label": f"{name}: {label}", "rpm": rpm,
                "pwm_percent": None, "mode": None, "writable": False,
                "pwm_path": None, "enable_path": None, "pwm_min": None, "pwm_max": None,
            })
    return fans


def public_fan(fan, managed=False):
    return {key: value for key, value in fan.items() if key not in {"pwm_path", "enable_path", "pwm_min", "pwm_max"}} | {
        "selectable": bool(fan["writable"] and (fan["mode"] >= 2 or managed)),
    }


def normalize_config(data, discovered, old_config=None, allow_missing=False):
    if not isinstance(data, dict):
        raise ValueError("Ungueltige Luefterkonfiguration")
    old_modes = (old_config or {}).get("auto_modes", {})
    by_id = {fan["id"]: fan for fan in discovered}
    groups = data.get("groups", [])
    if not isinstance(groups, list) or len(groups) > 8:
        raise ValueError("Maximal 8 Lueftergruppen erlaubt")
    used = set()
    clean_groups = []
    modes = {}
    for group in groups:
        if not isinstance(group, dict):
            raise ValueError("Ungueltige Lueftergruppe")
        sensor = group.get("sensor")
        mode = group.get("mode")
        fan_ids = group.get("fans", [])
        if sensor not in ("cpu", "gpu", "max") or mode not in ("threshold", "curve"):
            raise ValueError("Sensor oder Regelmodus ungueltig")
        if not isinstance(fan_ids, list) or not fan_ids or len(fan_ids) > 16:
            raise ValueError("Jede Gruppe braucht mindestens einen Luefter")
        for fan_id in fan_ids:
            fan = by_id.get(fan_id)
            if fan_id in used or (not allow_missing and (not fan or not fan["writable"])):
                raise ValueError("Luefter fehlt, ist doppelt zugeordnet oder nicht steuerbar")
            original_mode = old_modes.get(fan_id, fan["mode"] if fan else None)
            if original_mode is None:
                raise ValueError("Automatikmodus fuer Luefter unbekannt")
            if original_mode < 2:
                raise ValueError("Luefter ist bereits manuell geregelt; Automatikmodus fehlt")
            modes[fan_id] = original_mode
            used.add(fan_id)
        name = str(group.get("name", "")).strip()[:48] or f"Gruppe {len(clean_groups) + 1}"
        clean = {"name": name, "sensor": sensor, "mode": mode, "fans": fan_ids}
        if mode == "threshold":
            try:
                low = int(group.get("low_temp", 45))
                high = int(group.get("high_temp", 70))
                low_speed = int(group.get("low_percent", 50))
                high_speed = int(group.get("high_percent", 90))
                low_hold = int(group.get("low_seconds", 10))
                high_hold = int(group.get("high_seconds", 5))
            except (TypeError, ValueError):
                raise ValueError("Temperaturen, Haltezeiten und Prozentwerte muessen Zahlen sein") from None
            if not (20 <= low < high <= 84 and 40 <= low_speed <= high_speed <= 100 and 0 <= low_hold <= 300 and 0 <= high_hold <= 300):
                raise ValueError("Grenzen: 20-84 C, 40-100%, 0-300 Sekunden; hohe Werte muessen groesser sein")
            clean.update(low_temp=low, high_temp=high, low_percent=low_speed, high_percent=high_speed,
                         low_seconds=low_hold, high_seconds=high_hold)
        else:
            points = group.get("points", [])
            if not isinstance(points, list) or not 2 <= len(points) <= 6:
                raise ValueError("Kurve braucht 2 bis 6 Punkte")
            try:
                points = [{"temp": int(point["temp"]), "percent": int(point["percent"])} for point in points]
            except (KeyError, TypeError, ValueError):
                raise ValueError("Ungueltiger Kurvenpunkt") from None
            if any(not (20 <= point["temp"] <= 84 and 40 <= point["percent"] <= 100) for point in points):
                raise ValueError("Kurvenpunkte muessen zwischen 20-84 C und 40-100% liegen")
            if any(right["temp"] <= left["temp"] or right["percent"] < left["percent"] for left, right in zip(points, points[1:])):
                raise ValueError("Kurve muss mit der Temperatur ansteigen")
            clean["points"] = points
        clean_groups.append(clean)
    enabled = data.get("enabled") is True
    if enabled and not clean_groups:
        raise ValueError("Zum Aktivieren mindestens eine Gruppe anlegen")
    return {"enabled": enabled, "groups": clean_groups, "auto_modes": modes}


def curve_target(points, temperature):
    if temperature <= points[0]["temp"]:
        return points[0]["percent"]
    for left, right in zip(points, points[1:]):
        if temperature <= right["temp"]:
            fraction = (temperature - left["temp"]) / (right["temp"] - left["temp"])
            return round(left["percent"] + fraction * (right["percent"] - left["percent"]))
    return points[-1]["percent"]


class FanController:
    def __init__(self, config_file, read_temperature):
        self.config_file = Path(config_file)
        self.read_temperature = read_temperature
        self.lock = threading.RLock()
        self.startup_issue = ""
        self.config = self.load()
        self.runtime = {}
        self.active_ids = set()
        self.fault = self.startup_issue
        self.stop_event = threading.Event()
        self.startup_deadline = time.monotonic() + 120

    def load(self):
        try:
            data = json.loads(self.config_file.read_text(encoding="utf-8"))
            fans = discover_fans()
            config = normalize_config(data, fans, data, allow_missing=True)
            if config["enabled"] and not set(config["auto_modes"]).issubset({fan["id"] for fan in fans}):
                config["enabled"] = False
                self.startup_issue = "Gespeicherte Luefter nicht mehr als Mainboard-Kanaele erkannt; Regelung deaktiviert."
            return config
        except (OSError, ValueError):
            return dict(DEFAULT_CONFIG)

    def status(self):
        with self.lock:
            managed = set(self.config["auto_modes"])
            return {
                "config": {"enabled": self.config["enabled"], "groups": self.config["groups"]},
                "fans": [public_fan(fan, fan["id"] in managed) for fan in discover_fans()],
                "active": bool(self.active_ids),
                "fault": self.fault,
                "runtime": self.runtime,
            }

    def restore(self, config=None):
        with self.lock:
            config = config or self.config
            by_id = {fan["id"]: fan for fan in discover_fans()}
            failures = []
            for fan_id, auto_mode in config.get("auto_modes", {}).items():
                fan = by_id.get(fan_id)
                if fan and isinstance(fan["mode"], int) and fan["mode"] >= 2:
                    continue
                if fan and fan["writable"] and auto_mode >= 2:
                    try:
                        if auto_mode == 5:
                            check_smart_fan_curve(fan)
                        write_fan_attribute(fan, "enable_path", auto_mode)
                    except (OSError, RuntimeError) as exc:
                        failures.append(str(exc))
                        if auto_mode == 5 and isinstance(exc, OSError) and exc.errno == errno.EINVAL:
                            failures.append(
                                f"{fan['label']}: Smart-Fan-IV-Kurve ungueltig; "
                                "Automatik erst nach Korrektur der BIOS/UEFI-Kurve oder Neustart erneut pruefen"
                            )
                        if fan["mode"] == 1:
                            try:
                                write_fan_attribute(fan, "pwm_path", fan["pwm_max"])
                            except OSError as fallback_exc:
                                failures.append(str(fallback_exc))
                elif fan_id in self.active_ids:
                    failures.append(f"Luefter {fan_id} nicht mehr beschreibbar")
            self.active_ids.clear()
            self.runtime.clear()
            if failures:
                self.fault = "Automatik konnte nicht wiederhergestellt werden: " + "; ".join(failures)
                print(self.fault, flush=True)
            return failures

    def save(self, data):
        with self.lock:
            discovered = discover_fans()
            clean = normalize_config(data, discovered, self.config, allow_missing=data.get("enabled") is not True)
            failures = self.restore(self.config)
            if failures and clean["enabled"]:
                raise RuntimeError(self.fault)
            if clean["enabled"]:
                by_id = {fan["id"]: fan for fan in discover_fans()}
                for fan_id, auto_mode in clean["auto_modes"].items():
                    preflight_auto_mode(by_id[fan_id], auto_mode)
            restore_fault = self.fault if failures else ""
            self.config_file.parent.mkdir(parents=True, exist_ok=True)
            temp_file = self.config_file.with_suffix(".tmp")
            try:
                temp_file.write_text(json.dumps(clean, indent=2), encoding="utf-8")
                os.chmod(temp_file, 0o600)
                os.replace(temp_file, self.config_file)
            except OSError as exc:
                self.fault = f"Luefterkonfiguration konnte nicht gespeichert werden: {exc}"
                raise RuntimeError(self.fault) from exc
            self.config = clean
            self.fault = restore_fault
            self.startup_deadline = time.monotonic() + 120
            return self.status()

    def target_for_group(self, index, group, temp, now):
        if temp >= (90 if group["sensor"] == "cpu" else 85):
            return 100
        if group["mode"] == "curve":
            return curve_target(group["points"], temp)
        state = self.runtime.setdefault(str(index), {"side": None, "candidate": None, "since": now, "target": 100})
        candidate = "high" if temp >= group["high_temp"] else "low" if temp <= group["low_temp"] else None
        if candidate != state["candidate"]:
            state["candidate"] = candidate
            state["since"] = now
        if candidate and now - state["since"] >= group[f"{candidate}_seconds"]:
            state["side"] = candidate
            state["target"] = group[f"{candidate}_percent"]
        return state["target"]

    def tick(self):
        with self.lock:
            if not self.config["enabled"] or self.fault:
                return
            by_id = {fan["id"]: fan for fan in discover_fans()}
            used = set(self.config["auto_modes"])
            if not used.issubset(by_id):
                raise RuntimeError("Ein konfigurierter Luefter ist nicht mehr vorhanden")
            now = time.monotonic()
            temps = {sensor: self.read_temperature(sensor) for sensor in {group["sensor"] for group in self.config["groups"]}}
            for sensor, temp in temps.items():
                if temp is None:
                    if not self.active_ids and now < self.startup_deadline:
                        return
                    raise RuntimeError(f"Temperaturquelle {sensor} nicht verfuegbar")
            for index, group in enumerate(self.config["groups"]):
                sensor = group["sensor"]
                temp = temps[sensor]
                target = self.target_for_group(index, group, temp, now)
                state = self.runtime.setdefault(str(index), {"target": target})
                state["temperature"] = temp
                state["target"] = target
                for fan_id in group["fans"]:
                    fan = by_id[fan_id]
                    if not fan["writable"]:
                        raise RuntimeError("Luefterkanal nicht mehr beschreibbar")
                    if fan_id not in self.active_ids:
                        preflight_auto_mode(fan, self.config["auto_modes"][fan_id])
                        write_fan_attribute(fan, "enable_path", 1)
                        self.active_ids.add(fan_id)
                        write_fan_attribute(fan, "pwm_path", fan["pwm_max"])
                        current = 100
                    else:
                        current = fan["pwm_percent"]
                    step = 10
                    critical = temp >= (90 if sensor == "cpu" else 85)
                    speed = 100 if critical else min(target, current + step) if target > current else max(target, current - step)
                    pwm = max(fan["pwm_min"], round(fan["pwm_max"] * speed / 100))
                    write_fan_attribute(fan, "pwm_path", pwm)
                    state.setdefault("fans", {})[fan_id] = speed

    def loop(self):
        while not self.stop_event.wait(2):
            try:
                self.tick()
            except Exception as exc:
                with self.lock:
                    self.fault = str(exc)
                    self.restore()

    def start(self):
        self.restore()
        threading.Thread(target=self.loop, daemon=True, name="fan-controller").start()

    def stop(self):
        self.stop_event.set()
        self.restore()
