#!/usr/bin/env python3
import hashlib
import json
import os
import re
import shlex
import shutil
import smtplib
import socket
import ssl
import stat
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from email.message import EmailMessage
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from fan_control import FanController
from psu_control import PSU_IO_LOCK, PsuFanController
from psu_power_history import PsuPowerHistory


APP_NAME = os.environ.get("APP_NAME", "ai_desktop_server")
BASE_DIR = Path(os.environ.get("VLLM_WEBGUI_BASE_DIR", f"/opt/{APP_NAME}/vllm_webgui"))
CONFIG_FILE = Path(os.environ.get("VLLM_WEBGUI_CONFIG", str(BASE_DIR / "containers.json")))
HF_CACHE_BASE = Path(os.environ.get("VLLM_WEBGUI_HF_CACHE_DIR", str(BASE_DIR / "huggingface-cache")))
STATIC_DIR = Path(os.environ.get("VLLM_WEBGUI_STATIC_DIR", str(BASE_DIR / "static")))
STARTUP_STATS_FILE = Path(os.environ.get("VLLM_WEBGUI_STARTUP_STATS", str(BASE_DIR / "startup_stats.json")))
UI_SETTINGS_FILE = Path(os.environ.get("VLLM_WEBGUI_UI_SETTINGS", str(BASE_DIR / "ui_settings.json")))
NVIDIA_POWER_FILE = Path(os.environ.get("VLLM_WEBGUI_NVIDIA_POWER", str(BASE_DIR / "nvidia_power.json")))
FAN_CONTROL_FILE = Path(os.environ.get("VLLM_WEBGUI_FAN_CONTROL", str(BASE_DIR / "fan_settings.json")))
PSU_FAN_CONFIG_FILE = Path(os.environ.get("VLLM_WEBGUI_PSU_FAN_CONFIG", str(BASE_DIR / "psu_fan_settings.json")))
PSU_FAN_MARKER_FILE = Path(os.environ.get("VLLM_WEBGUI_PSU_FAN_MARKER", str(BASE_DIR / "psu_fan_active.json")))
PSU_POWER_HISTORY_FILE = Path(os.environ.get("VLLM_WEBGUI_PSU_POWER_HISTORY", str(BASE_DIR / "psu_power_history.json")))
THERMAL_CLASS_DIR = Path("/sys/class/thermal")
PSU_HWMON_ROOT = Path("/sys/class/hwmon")
HOST = os.environ.get("VLLM_WEBGUI_HOST", "0.0.0.0")
PORT = int(os.environ.get("VLLM_WEBGUI_PORT", "18000"))
START_NOTIFICATION_API_TIMEOUT = int(os.environ.get("VLLM_WEBGUI_START_NOTIFY_TIMEOUT", "1800"))

DEFAULT_IMAGE = "vllm/vllm-openai:latest"
DEFAULT_MODEL = "Qwen/Qwen3-0.6B"
RUNNER_VERSION = "2026-12-04-hwmon-psu-filter"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{1,63}$")
PERCENT_RE = re.compile(r"(?<!\d)(100|[0-9]{1,2})(?:\.\d+)?%")
SIZE_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*([KMGT]?i?B)\s*/\s*([0-9]+(?:\.[0-9]+)?)\s*([KMGT]?i?B)", re.IGNORECASE)
SPLIT_GGUF_RE = re.compile(r"^(?P<prefix>.+-)(?P<index>\d+)-of-(?P<total>\d+)(?P<suffix>\.gguf)$", re.IGNORECASE)
THROUGHPUT_RE = re.compile(
    r"Avg prompt throughput:\s*([0-9]+(?:\.[0-9]+)?)\s*tokens/s,\s*"
    r"Avg generation throughput:\s*([0-9]+(?:\.[0-9]+)?)\s*tokens/s",
    re.IGNORECASE,
)
KV_CACHE_RE = re.compile(r"GPU KV cache usage:\s*([0-9]+(?:\.[0-9]+)?)%", re.IGNORECASE)
PREFIX_HIT_RE = re.compile(r"Prefix cache hit rate:\s*([0-9]+(?:\.[0-9]+)?)%", re.IGNORECASE)

jobs = {}
jobs_lock = threading.Lock()
config_lock = threading.Lock()
startup_lock = threading.Lock()
ui_settings_lock = threading.Lock()
power_settings_lock = threading.Lock()
cpu_lock = threading.Lock()
notification_lock = threading.Lock()
last_cpu_sample = None
notification_state = {}
expected_stop_until = {}
system_alert_state = {}

DEFAULT_UI_SETTINGS = {
    "theme": "dark",
    "design": "default",
    "poll": {
        "overview": 5000,
        "system": 2000,
        "containers": 3000,
        "logs": 1500,
    },
    "cards": {
        "overview": True,
        "system": True,
        "form": True,
        "logs": True,
    },
    "view": {
        "containerLimit": 5,
        "modelSizeWarnReserveGb": 8,
        "containerSort": "port",
        "containerSortDirection": "asc",
        "ramSizeUnit": "GB",
        "vramSizeUnit": "GB",
        "diskSizeUnit": "GB",
        "systemTempUnit": "C",
        "cpuTempUnit": "C",
        "cpuTempSource": "auto",
        "showThroughput": True,
    },
    "notifications": {
        "ntfy": {
            "enabled": False,
            "server": "https://ntfy.sh",
            "topic": "",
            "token": "",
        },
        "email": {
            "enabled": False,
            "smtp_host": "",
            "smtp_port": 587,
            "username": "",
            "password": "",
            "from_addr": "",
            "to_addr": "",
            "use_tls": True,
            "use_ssl": False,
        },
        "telegram": {
            "enabled": False,
            "bot_token": "",
            "chat_id": "",
        },
    },
    "selected_disks": None,
}


def run(cmd, check=False, timeout=None):
    proc = subprocess.run(cmd, text=True, capture_output=True, timeout=timeout)
    if check and proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or f"command failed: {cmd}")
    return proc


def docker_available():
    return shutil.which("docker") is not None


def docker_daemon_ready():
    if not docker_available():
        return False
    try:
        return run(["docker", "info"], timeout=5).returncode == 0
    except Exception:
        return False


def nvidia_smi_ok():
    return shutil.which("nvidia-smi") is not None and run(["nvidia-smi"]).returncode == 0


def nvidia_versions():
    info = {
        "nvidia_smi_version": "",
        "driver_version": "",
        "cuda_version": "",
    }
    if shutil.which("nvidia-smi") is None:
        return info
    proc = run(["nvidia-smi"], timeout=5)
    if proc.returncode != 0:
        return info
    text = proc.stdout
    smi = re.search(r"NVIDIA-SMI\s+([^\s|]+)", text)
    driver = re.search(r"Driver Version:\s*([^\s|]+)", text)
    cuda = re.search(r"CUDA Version:\s*([^\s|]+)", text)
    if smi:
        info["nvidia_smi_version"] = smi.group(1)
    if driver:
        info["driver_version"] = driver.group(1)
    if cuda:
        info["cuda_version"] = cuda.group(1)
    return info


def parse_watts(value):
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.upper() == "N/A":
        return None
    match = re.search(r"(-?\d+(?:\.\d+)?)", text)
    if not match:
        return None
    try:
        return round(float(match.group(1)), 2)
    except ValueError:
        return None


def normalize_nvidia_power_settings(data):
    data = data if isinstance(data, dict) else {}
    limit = parse_watts(data.get("power_limit"))
    return {
        "enabled": data.get("enabled", True) is not False,
        "power_limit": limit,
        "persistence_mode": bool(data.get("persistence_mode", False)),
        "updated_at": str(data.get("updated_at", "") or ""),
    }


def load_nvidia_power_settings():
    with power_settings_lock:
        if not NVIDIA_POWER_FILE.exists():
            return normalize_nvidia_power_settings({})
        try:
            return normalize_nvidia_power_settings(json.loads(NVIDIA_POWER_FILE.read_text(encoding="utf-8")))
        except Exception:
            return normalize_nvidia_power_settings({})


def save_nvidia_power_settings(power_limit, persistence_mode):
    settings = normalize_nvidia_power_settings({
        "enabled": True,
        "power_limit": power_limit,
        "persistence_mode": persistence_mode,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    })
    with power_settings_lock:
        BASE_DIR.mkdir(parents=True, exist_ok=True)
        NVIDIA_POWER_FILE.write_text(json.dumps(settings, indent=2, sort_keys=True), encoding="utf-8")
        os.chmod(NVIDIA_POWER_FILE, 0o600)
    return settings


def nvidia_container_toolkit_ok():
    if shutil.which("nvidia-ctk") is None:
        return False
    proc = run(["dpkg-query", "-W", "-f=${Status}", "nvidia-container-toolkit"])
    return proc.returncode == 0 and "install ok installed" in proc.stdout


def docker_nvidia_runtime_ok():
    return '"nvidia"' in docker_info_runtimes()


def load_config():
    with config_lock:
        if not CONFIG_FILE.exists():
            return {"containers": []}
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {"containers": []}


def save_config(cfg):
    with config_lock:
        BASE_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(json.dumps(cfg, indent=2, sort_keys=True), encoding="utf-8")
        os.chmod(CONFIG_FILE, 0o600)


def ui_int(value, default, minimum):
    try:
        return max(minimum, int(value))
    except (TypeError, ValueError):
        return default


def monitor_limit(value, default, minimum=0, maximum=100):
    try:
        return max(minimum, min(maximum, int(value)))
    except (TypeError, ValueError):
        return default


def normalize_notification_monitors(data):
    data = data if isinstance(data, dict) else {}
    disks = data.get("disks") if isinstance(data.get("disks"), dict) else {}
    error = data.get("error") if isinstance(data.get("error"), dict) else {}
    cleaned_disks = {}
    for key, value in disks.items():
        value = value if isinstance(value, dict) else {}
        cleaned_disks[str(key)] = {
            "enabled": bool(value.get("enabled", False)),
            "limit": monitor_limit(value.get("limit"), 90, 1, 100),
        }
    return {
        "error": {"enabled": error.get("enabled", True) is not False},
        "start": {
            "enabled": bool(data.get("start", {}).get("enabled", False)) if isinstance(data.get("start"), dict) else False,
        },
        "stop": {
            "enabled": bool(data.get("stop", {}).get("enabled", False)) if isinstance(data.get("stop"), dict) else False,
        },
        "notify_toggle": {
            "enabled": bool(data.get("notify_toggle", {}).get("enabled", False)) if isinstance(data.get("notify_toggle"), dict) else False,
        },
        "temp": {
            "enabled": bool(data.get("temp", {}).get("enabled", False)) if isinstance(data.get("temp"), dict) else False,
            "limit": monitor_limit(data.get("temp", {}).get("limit") if isinstance(data.get("temp"), dict) else None, 90, 1, 120),
        },
        "vram": {
            "enabled": bool(data.get("vram", {}).get("enabled", False)) if isinstance(data.get("vram"), dict) else False,
            "limit": monitor_limit(data.get("vram", {}).get("limit") if isinstance(data.get("vram"), dict) else None, 97, 1, 100),
        },
        "ram": {
            "enabled": bool(data.get("ram", {}).get("enabled", False)) if isinstance(data.get("ram"), dict) else False,
            "limit": monitor_limit(data.get("ram", {}).get("limit") if isinstance(data.get("ram"), dict) else None, 90, 1, 100),
        },
        "disks": cleaned_disks,
    }


def normalize_notifications(data):
    data = data if isinstance(data, dict) else {}
    ntfy = data.get("ntfy") if isinstance(data.get("ntfy"), dict) else {}
    email = data.get("email") if isinstance(data.get("email"), dict) else {}
    telegram = data.get("telegram") if isinstance(data.get("telegram"), dict) else {}
    return {
        "ntfy": {
            "enabled": bool(ntfy.get("enabled", DEFAULT_UI_SETTINGS["notifications"]["ntfy"]["enabled"])),
            "server": str(ntfy.get("server", DEFAULT_UI_SETTINGS["notifications"]["ntfy"]["server"]) or "").strip(),
            "topic": str(ntfy.get("topic", "") or "").strip(),
            "token": str(ntfy.get("token", "") or ""),
            "monitors": normalize_notification_monitors(ntfy.get("monitors")),
        },
        "email": {
            "enabled": bool(email.get("enabled", DEFAULT_UI_SETTINGS["notifications"]["email"]["enabled"])),
            "smtp_host": str(email.get("smtp_host", "") or "").strip(),
            "smtp_port": ui_int(email.get("smtp_port"), DEFAULT_UI_SETTINGS["notifications"]["email"]["smtp_port"], 1),
            "username": str(email.get("username", "") or "").strip(),
            "password": str(email.get("password", "") or ""),
            "from_addr": str(email.get("from_addr", "") or "").strip(),
            "to_addr": str(email.get("to_addr", "") or "").strip(),
            "use_tls": bool(email.get("use_tls", DEFAULT_UI_SETTINGS["notifications"]["email"]["use_tls"])) and not bool(email.get("use_ssl", False)),
            "use_ssl": bool(email.get("use_ssl", DEFAULT_UI_SETTINGS["notifications"]["email"]["use_ssl"])),
            "monitors": normalize_notification_monitors(email.get("monitors")),
        },
        "telegram": {
            "enabled": bool(telegram.get("enabled", DEFAULT_UI_SETTINGS["notifications"]["telegram"]["enabled"])),
            "bot_token": str(telegram.get("bot_token", "") or "").strip(),
            "chat_id": str(telegram.get("chat_id", "") or "").strip(),
            "monitors": normalize_notification_monitors(telegram.get("monitors")),
        },
    }


def normalize_ui_settings(data):
    data = data if isinstance(data, dict) else {}
    poll = data.get("poll") if isinstance(data.get("poll"), dict) else {}
    cards = data.get("cards") if isinstance(data.get("cards"), dict) else {}
    view = data.get("view") if isinstance(data.get("view"), dict) else {}
    selected_disks = data.get("selected_disks")
    if selected_disks is not None:
        selected_disks = [str(item) for item in selected_disks] if isinstance(selected_disks, list) else None
    sort_fields = {"port", "name", "startup", "status", "api_ready"}
    sort_directions = {"asc", "desc"}
    size_units = {"GB", "TB"}
    temp_units = {"C", "F"}
    container_sort = view.get("containerSort")
    if container_sort == "running":
        container_sort = "status"
    container_sort_direction = view.get("containerSortDirection")
    old_system_size_unit = view.get("systemSizeUnit")
    ram_size_unit = view.get("ramSizeUnit", old_system_size_unit)
    vram_size_unit = view.get("vramSizeUnit", old_system_size_unit)
    disk_size_unit = view.get("diskSizeUnit", old_system_size_unit)
    system_temp_unit = view.get("systemTempUnit")
    cpu_temp_unit = view.get("cpuTempUnit")
    cpu_temp_source = view.get("cpuTempSource")
    return {
        "theme": data.get("theme") if data.get("theme") in ("dark", "day") else DEFAULT_UI_SETTINGS["theme"],
        "design": data.get("design") if data.get("design") in ("default", "neonsys-cyberpunk", "aurora-mesh-gradient", "aura-glassmorphism") else DEFAULT_UI_SETTINGS["design"],
        "poll": {
            "overview": ui_int(poll.get("overview"), DEFAULT_UI_SETTINGS["poll"]["overview"], 1000),
            "system": ui_int(poll.get("system"), DEFAULT_UI_SETTINGS["poll"]["system"], 500),
            "containers": ui_int(poll.get("containers"), DEFAULT_UI_SETTINGS["poll"]["containers"], 1000),
            "logs": ui_int(poll.get("logs"), DEFAULT_UI_SETTINGS["poll"]["logs"], 500),
        },
        "cards": {
            "overview": bool(cards.get("overview", DEFAULT_UI_SETTINGS["cards"]["overview"])),
            "system": bool(cards.get("system", DEFAULT_UI_SETTINGS["cards"]["system"])),
            "form": bool(cards.get("form", DEFAULT_UI_SETTINGS["cards"]["form"])),
            "logs": bool(cards.get("logs", DEFAULT_UI_SETTINGS["cards"]["logs"])),
        },
        "view": {
            "containerLimit": ui_int(view.get("containerLimit"), DEFAULT_UI_SETTINGS["view"]["containerLimit"], 1),
            "modelSizeWarnReserveGb": ui_int(view.get("modelSizeWarnReserveGb"), DEFAULT_UI_SETTINGS["view"]["modelSizeWarnReserveGb"], 0),
            "containerSort": container_sort if container_sort in sort_fields else DEFAULT_UI_SETTINGS["view"]["containerSort"],
            "containerSortDirection": container_sort_direction if container_sort_direction in sort_directions else DEFAULT_UI_SETTINGS["view"]["containerSortDirection"],
            "ramSizeUnit": ram_size_unit if ram_size_unit in size_units else DEFAULT_UI_SETTINGS["view"]["ramSizeUnit"],
            "vramSizeUnit": vram_size_unit if vram_size_unit in size_units else DEFAULT_UI_SETTINGS["view"]["vramSizeUnit"],
            "diskSizeUnit": disk_size_unit if disk_size_unit in size_units else DEFAULT_UI_SETTINGS["view"]["diskSizeUnit"],
            "systemTempUnit": system_temp_unit if system_temp_unit in temp_units else DEFAULT_UI_SETTINGS["view"]["systemTempUnit"],
            "cpuTempUnit": cpu_temp_unit if cpu_temp_unit in temp_units else DEFAULT_UI_SETTINGS["view"]["cpuTempUnit"],
            "cpuTempSource": cpu_temp_source if isinstance(cpu_temp_source, str) and (cpu_temp_source == "auto" or re.fullmatch(r"thermal_zone\d+", cpu_temp_source)) else DEFAULT_UI_SETTINGS["view"]["cpuTempSource"],
            "showThroughput": view.get("showThroughput", DEFAULT_UI_SETTINGS["view"]["showThroughput"]) is not False,
        },
        "notifications": normalize_notifications(data.get("notifications")),
        "selected_disks": selected_disks,
    }


def load_ui_settings():
    with ui_settings_lock:
        if not UI_SETTINGS_FILE.exists():
            return normalize_ui_settings(DEFAULT_UI_SETTINGS)
        try:
            return normalize_ui_settings(json.loads(UI_SETTINGS_FILE.read_text(encoding="utf-8")))
        except Exception:
            return normalize_ui_settings(DEFAULT_UI_SETTINGS)


def save_ui_settings(settings):
    cleaned = normalize_ui_settings(settings)
    with ui_settings_lock:
        BASE_DIR.mkdir(parents=True, exist_ok=True)
        UI_SETTINGS_FILE.write_text(json.dumps(cleaned, indent=2, sort_keys=True), encoding="utf-8")
        os.chmod(UI_SETTINGS_FILE, 0o600)
    return cleaned


def notification_configured(kind, settings=None):
    notifications = (settings or load_ui_settings()).get("notifications", {})
    if kind == "ntfy":
        cfg = notifications.get("ntfy", {})
        return bool(cfg.get("enabled") and cfg.get("server") and cfg.get("topic"))
    if kind == "email":
        cfg = notifications.get("email", {})
        return bool(cfg.get("enabled") and cfg.get("smtp_host") and cfg.get("from_addr") and cfg.get("to_addr"))
    if kind == "telegram":
        cfg = notifications.get("telegram", {})
        return bool(cfg.get("enabled") and cfg.get("bot_token") and cfg.get("chat_id"))
    return False


def notifications_available(settings=None):
    return any(notification_configured(kind, settings) for kind in ("ntfy", "email", "telegram"))


def notification_monitor_enabled(cfg, monitor_type="error", disk_key=None):
    monitors = cfg.get("monitors") if isinstance(cfg.get("monitors"), dict) else normalize_notification_monitors({})
    if monitor_type == "disk":
        disks = monitors.get("disks") if isinstance(monitors.get("disks"), dict) else {}
        disk_cfg = disks.get(disk_key, {}) if disk_key else {}
        return bool(isinstance(disk_cfg, dict) and disk_cfg.get("enabled", False))
    monitor = monitors.get(monitor_type, {})
    return bool(isinstance(monitor, dict) and monitor.get("enabled", False))


def send_ntfy(cfg, title, message):
    server = str(cfg.get("server", "")).strip().rstrip("/")
    topic = urllib.parse.quote(str(cfg.get("topic", "")).strip().strip("/"), safe="")
    if not server or not topic:
        raise RuntimeError("NTFY braucht Server und Topic")
    req = urllib.request.Request(f"{server}/{topic}", data=message.encode("utf-8"), method="POST")
    req.add_header("Title", title)
    req.add_header("Priority", "high")
    token = str(cfg.get("token", "") or "")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=12) as res:
        if res.status >= 400:
            raise RuntimeError(f"NTFY Fehler: HTTP {res.status}")


def send_email(cfg, title, message):
    host = str(cfg.get("smtp_host", "")).strip()
    port = int(cfg.get("smtp_port", 587) or 587)
    from_addr = str(cfg.get("from_addr", "")).strip()
    to_addr = str(cfg.get("to_addr", "")).strip()
    if not host or not from_addr or not to_addr:
        raise RuntimeError("eMail braucht SMTP Host, Absender und Empfaenger")
    mail = EmailMessage()
    mail["Subject"] = title
    mail["From"] = from_addr
    mail["To"] = to_addr
    mail.set_content(message)
    if cfg.get("use_ssl", False):
        with smtplib.SMTP_SSL(host, port, timeout=15, context=ssl.create_default_context()) as smtp:
            if cfg.get("username"):
                smtp.login(cfg.get("username"), cfg.get("password", ""))
            smtp.send_message(mail)
    elif cfg.get("use_tls", True):
        with smtplib.SMTP(host, port, timeout=15) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            if cfg.get("username"):
                smtp.login(cfg.get("username"), cfg.get("password", ""))
            smtp.send_message(mail)
    else:
        with smtplib.SMTP(host, port, timeout=15) as smtp:
            if cfg.get("username"):
                smtp.login(cfg.get("username"), cfg.get("password", ""))
            smtp.send_message(mail)


def send_telegram(cfg, title, message):
    token = str(cfg.get("bot_token", "")).strip()
    chat_id = str(cfg.get("chat_id", "")).strip()
    if not token or not chat_id:
        raise RuntimeError("Telegram braucht Bot Token und Chat ID")
    payload = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": f"{title}\n\n{message}",
    }).encode("utf-8")
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=payload, method="POST")
    with urllib.request.urlopen(req, timeout=12) as res:
        if res.status >= 400:
            raise RuntimeError(f"Telegram Fehler: HTTP {res.status}")


def send_notification(kind, cfg, title, message):
    if kind == "ntfy":
        send_ntfy(cfg, title, message)
    elif kind == "email":
        send_email(cfg, title, message)
    elif kind == "telegram":
        send_telegram(cfg, title, message)
    else:
        raise RuntimeError("Unbekannter Benachrichtigungs-Typ")


def send_configured_notifications(title, message, settings=None, monitor_type="error", disk_key=None):
    settings = settings or load_ui_settings()
    notifications = settings.get("notifications", {})
    errors = []
    sent = []
    for kind in ("ntfy", "email", "telegram"):
        cfg = notifications.get(kind, {})
        if not notification_configured(kind, settings) or not notification_monitor_enabled(cfg, monitor_type, disk_key):
            continue
        try:
            send_notification(kind, cfg, title, message)
            sent.append(kind)
        except Exception as exc:
            errors.append(f"{kind}: {exc}")
    if errors and not sent:
        raise RuntimeError("; ".join(errors))
    return {"sent": sent, "errors": errors}


def notification_message(name, reason, item=None):
    lines = [
        f"Container: {name}",
        f"Fehler: {reason}",
        f"Zeit: {time.strftime('%Y-%m-%d %H:%M:%S')}",
    ]
    if item:
        lines.append(f"Port: {item.get('port', '')}")
        lines.append(f"Modell: {item.get('model', '')}")
    return "\n".join(lines)


def container_event_message(name, event, item=None, api_ready=False):
    lines = [
        f"Container: {name}",
        f"Meldung: {event}",
        f"Zeit: {time.strftime('%Y-%m-%d %H:%M:%S')}",
    ]
    if item:
        lines.append(f"Port: {item.get('port', '')}")
        lines.append(f"Modell: {item.get('model', '')}")
        if api_ready:
            lines.append("API Status: API bereit")
            lines.append(f"API URL: {api_base_url(item)}")
            lines.append(f"Models URL: {api_models_url(item)}")
    return "\n".join(lines)


def notify_container_event(name, monitor_type, event, item=None, job_id=None, require_container_notify=True, api_ready=False):
    if require_container_notify and not (item or {}).get("notify"):
        return
    try:
        send_configured_notifications(
            f"vLLM Container: {event}",
            container_event_message(name, event, item, api_ready=api_ready),
            monitor_type=monitor_type,
        )
    except Exception as exc:
        message = f"Benachrichtigung fehlgeschlagen ({monitor_type}): {exc}"
        if job_id:
            append_job(job_id, message)
        else:
            print(f"vLLM WebGUI {message}", flush=True)


def system_notification_message(label, value, limit, unit="%"):
    return "\n".join([
        f"Monitor: {label}",
        f"Wert: {value}{unit}",
        f"Limit: {limit}{unit}",
        f"Zeit: {time.strftime('%Y-%m-%d %H:%M:%S')}",
    ])


def disk_key(disk):
    return f"{disk.get('source', '')}|{disk.get('mount', '')}"


def displayed_disks(metrics, settings):
    disks = metrics.get("disks", [])
    selected = settings.get("selected_disks")
    if selected is None:
        return disks[:1]
    selected_set = set(selected)
    return [disk for disk in disks if disk_key(disk) in selected_set]


def alert_transition_key(key, active):
    with notification_lock:
        previous = bool(system_alert_state.get(key, False))
        if active:
            if previous:
                return False
            system_alert_state[key] = True
            return True
        system_alert_state[key] = False
        return False


def notify_metric_if_needed(kind, cfg, metric_key, monitor_type, label, value, limit, unit="%", disk_key_value=None):
    active = value is not None and float(value) > float(limit)
    state_key = f"{kind}:{metric_key}:{disk_key_value or ''}"
    should_send = alert_transition_key(state_key, active)
    if not should_send:
        return
    title = f"vLLM Monitor: {label} > {limit}{unit}"
    message = system_notification_message(label, value, limit, unit)
    send_notification(kind, cfg, title, message)


def mark_expected_stop(name, seconds=180):
    with notification_lock:
        expected_stop_until[name] = time.time() + seconds


def expected_stop(name):
    with notification_lock:
        until = expected_stop_until.get(name, 0)
        if until and until >= time.time():
            return True
        expected_stop_until.pop(name, None)
        return False


def load_startup_stats_unlocked():
    if not STARTUP_STATS_FILE.exists():
        return {"containers": {}}
    try:
        return json.loads(STARTUP_STATS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"containers": {}}


def save_startup_stats_unlocked(stats):
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    STARTUP_STATS_FILE.write_text(json.dumps(stats, indent=2, sort_keys=True), encoding="utf-8")
    os.chmod(STARTUP_STATS_FILE, 0o600)


def startup_entry_unlocked(stats, name):
    containers = stats.setdefault("containers", {})
    return containers.setdefault(name, {"cold": [], "restart": []})


def rename_startup_stats(old_name, new_name):
    if not old_name or old_name == new_name:
        return
    with startup_lock:
        stats = load_startup_stats_unlocked()
        containers = stats.setdefault("containers", {})
        if old_name not in containers:
            return
        new_entry = containers.setdefault(new_name, {"cold": [], "restart": []})
        old_entry = containers.pop(old_name)
        for key, value in old_entry.items():
            if key not in new_entry or not new_entry.get(key):
                new_entry[key] = value
        save_startup_stats_unlocked(stats)


def record_start_attempt(name, kind):
    with startup_lock:
        stats = load_startup_stats_unlocked()
        entry = startup_entry_unlocked(stats, name)
        entry["active"] = {"started_at": time.time(), "kind": kind}
        save_startup_stats_unlocked(stats)


def ensure_start_attempt(name, kind):
    with startup_lock:
        stats = load_startup_stats_unlocked()
        entry = startup_entry_unlocked(stats, name)
        if entry.get("active"):
            return
        entry["active"] = {"started_at": time.time(), "kind": kind}
        save_startup_stats_unlocked(stats)


def clear_start_attempt(name):
    with startup_lock:
        stats = load_startup_stats_unlocked()
        entry = stats.get("containers", {}).get(name)
        if entry and entry.pop("active", None):
            save_startup_stats_unlocked(stats)


def record_api_ready(name):
    with startup_lock:
        stats = load_startup_stats_unlocked()
        entry = stats.get("containers", {}).get(name)
        if not entry or not entry.get("active"):
            return
        active = entry.pop("active")
        duration = max(0, int(time.time() - float(active.get("started_at", time.time()))))
        if duration < 2:
            save_startup_stats_unlocked(stats)
            return
        kind = active.get("kind") if active.get("kind") in ("cold", "restart") else "restart"
        samples = entry.setdefault(kind, [])
        samples.append({"duration": duration, "ts": int(time.time())})
        entry[kind] = samples[-8:]
        entry["last"] = {"duration": duration, "kind": kind, "ts": int(time.time())}
        save_startup_stats_unlocked(stats)


def average_duration(samples):
    durations = [int(sample.get("duration", 0)) for sample in samples if int(sample.get("duration", 0)) > 0]
    if not durations:
        return None
    return int(sum(durations[-5:]) / len(durations[-5:]))


def format_duration(seconds):
    if seconds is None:
        return ""
    seconds = max(0, int(seconds))
    minutes, secs = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def format_runtime_duration(seconds):
    seconds = max(0, int(seconds or 0))
    minutes, secs = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days}d {hours:02d}h"
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def runtime_status_for(name, api_ready):
    now = time.time()
    with startup_lock:
        stats = load_startup_stats_unlocked()
        entry = startup_entry_unlocked(stats, name)
        runtime = entry.setdefault("runtime", {})
        total = max(0.0, float(runtime.get("total_seconds", 0) or 0))
        last_seen = runtime.get("last_ready_seen_at")
        changed = False

        if api_ready:
            if last_seen:
                delta = max(0.0, now - float(last_seen))
                if delta >= 0.5:
                    total += delta
                    changed = True
            else:
                runtime["active_since"] = now
                changed = True
            runtime["last_ready_seen_at"] = now
            runtime["active"] = True
            runtime["total_seconds"] = int(total)
            runtime["updated_at"] = int(now)
        else:
            if runtime.get("active") or runtime.get("last_ready_seen_at") or runtime.get("active_since"):
                if last_seen:
                    total += max(0.0, now - float(last_seen))
                    runtime["total_seconds"] = int(total)
                runtime["active"] = False
                runtime.pop("last_ready_seen_at", None)
                runtime.pop("active_since", None)
                runtime["updated_at"] = int(now)
                changed = True

        if changed:
            save_startup_stats_unlocked(stats)

        total_seconds = int(runtime.get("total_seconds", 0) or 0)
        return {
            "total_seconds": total_seconds,
            "text": f"Laufzeit {format_runtime_duration(total_seconds)}",
            "active": bool(api_ready),
        }


def finalize_runtime_tracking(name):
    now = time.time()
    with startup_lock:
        stats = load_startup_stats_unlocked()
        entry = stats.get("containers", {}).get(name)
        if not entry:
            return
        runtime = entry.setdefault("runtime", {})
        last_seen = runtime.get("last_ready_seen_at")
        total = max(0.0, float(runtime.get("total_seconds", 0) or 0))
        if last_seen:
            total += max(0.0, now - float(last_seen))
        runtime["total_seconds"] = int(total)
        runtime["active"] = False
        runtime.pop("last_ready_seen_at", None)
        runtime.pop("active_since", None)
        runtime["updated_at"] = int(now)
        save_startup_stats_unlocked(stats)


def set_runtime_seconds(name, seconds):
    seconds = max(0, int(seconds or 0))
    item = find_config(name)
    api_ready = api_status_ready(item) if item and container_running(name) else False
    now = time.time()
    with startup_lock:
        stats = load_startup_stats_unlocked()
        entry = startup_entry_unlocked(stats, name)
        runtime = entry.setdefault("runtime", {})
        runtime["total_seconds"] = seconds
        runtime["active"] = bool(api_ready)
        runtime["updated_at"] = int(now)
        if api_ready:
            runtime["last_ready_seen_at"] = now
            runtime.setdefault("active_since", now)
        else:
            runtime.pop("last_ready_seen_at", None)
            runtime.pop("active_since", None)
        save_startup_stats_unlocked(stats)
        return {
            "total_seconds": seconds,
            "text": f"Laufzeit {format_runtime_duration(seconds)}",
            "active": bool(api_ready),
        }


def startup_status_for(name, status, api_ready):
    if api_ready:
        record_api_ready(name)
    elif status == "running" and not latest_start_job_for(name):
        ensure_start_attempt(name, "restart")
    elif status != "running" and not latest_start_job_for(name):
        clear_start_attempt(name)

    with startup_lock:
        stats = load_startup_stats_unlocked()
        entry = stats.get("containers", {}).get(name, {})
        active = entry.get("active")
        last = entry.get("last")

        if active and not api_ready:
            kind = active.get("kind") if active.get("kind") in ("cold", "restart") else "restart"
            elapsed = max(0, int(time.time() - float(active.get("started_at", time.time()))))
            estimate = average_duration(entry.get(kind, []))
            if estimate:
                text = f"Startzeit: {format_duration(elapsed)} / ca. {format_duration(estimate)}"
                title = "Schaetzung aus bisherigen normalen Neustarts." if kind == "restart" else "Schaetzung aus bisherigen Erststarts/Neuaufbauten mit Pull/Download."
                sort_seconds = estimate
            else:
                text = f"Startzeit: Berechnung ({format_duration(elapsed)})"
                title = "Noch keine verlaessliche Startzeit. Erststart, Docker-Pull und Modelldownload koennen deutlich laenger dauern."
                sort_seconds = None
            return {"text": text, "title": title, "state": "measuring", "kind": kind, "sort_seconds": sort_seconds}

        restart_estimate = average_duration(entry.get("restart", []))
        cold_estimate = average_duration(entry.get("cold", []))
        if restart_estimate:
            title = "Ungefaehre API-Startzeit nach einem normalen Neustart. Erststart/Pull/Download dauert laenger."
            return {"text": f"Startzeit ca. {format_duration(restart_estimate)}", "title": title, "state": "estimated", "kind": "restart", "sort_seconds": restart_estimate}
        if cold_estimate:
            title = "Bisher nur Erststart/Neuaufbau gemessen. Normale Neustarts werden spaeter genauer."
            return {"text": f"Startzeit ca. {format_duration(cold_estimate)}", "title": title, "state": "estimated", "kind": "cold", "sort_seconds": cold_estimate}
        if last:
            duration = int(last.get("duration", 0) or 0)
            return {"text": f"Letzter Start {format_duration(duration)}", "title": "Noch zu wenig Daten fuer eine stabile Schaetzung.", "state": "last", "kind": last.get("kind", ""), "sort_seconds": duration or None}
    return {"text": "Startzeit: Berechnung", "title": "Noch keine erfolgreiche Startzeit gemessen.", "state": "unknown", "kind": "", "sort_seconds": None}


def list_configured():
    cfg = load_config()
    return cfg.get("containers", [])


def find_config(name):
    for item in list_configured():
        if item.get("name") == name:
            return item
    return None


def upsert_config(item):
    cfg = load_config()
    containers = [c for c in cfg.get("containers", []) if c.get("name") != item["name"]]
    containers.append(item)
    cfg["containers"] = sorted(containers, key=lambda c: c.get("name", ""))
    save_config(cfg)


def rename_cache_dir(old_name, new_name):
    if not old_name or old_name == new_name:
        return
    old_dir = HF_CACHE_BASE / old_name
    new_dir = HF_CACHE_BASE / new_name
    if not old_dir.exists():
        return
    if new_dir.exists():
        if new_dir.is_dir() and not any(new_dir.iterdir()):
            new_dir.rmdir()
        else:
            raise ValueError(f"Cache-Ordner fuer neuen Namen existiert bereits: {new_dir}")
    if new_dir.exists():
        raise ValueError(f"Cache-Ordner fuer neuen Namen existiert bereits: {new_dir}")
    old_dir.rename(new_dir)


def hf_repo_cache_name(repo_id):
    return "models--" + repo_id.replace("/", "--")


def repo_id_from_cache_name(name):
    if not name.startswith("models--"):
        return ""
    return name.removeprefix("models--").replace("--", "/")


def is_hf_repo_id(value):
    text = str(value or "").strip()
    if not text or text.startswith("/") or "://" in text:
        return False
    if ":" in text:
        text = text.split(":", 1)[0]
    return "/" in text and not text.startswith(".")


def hf_repo_refs(item):
    refs = set()
    candidates = []
    if item.get("model_format") in ("hf", "hf_mirror"):
        candidates.append(item.get("model", ""))
    if item.get("model_format") == "gguf":
        candidates.extend([
            item.get("gguf_repo", ""),
            item.get("tokenizer", ""),
            item.get("hf_config_path", ""),
        ])
    for value in candidates:
        if is_hf_repo_id(value):
            refs.add(str(value).strip().split(":", 1)[0])
    return refs


def model_cache_dir(item):
    root = HF_CACHE_BASE / item["name"]
    if item.get("model_format") == "hf_mirror":
        source = hashlib.sha256(item["mirror_endpoint"].encode("utf-8")).hexdigest()
        return root / "mirrors" / source
    return root


def cleanup_stale_hf_cache(item):
    cache_dir = model_cache_dir(item)
    if not cache_dir.exists() or not cache_dir.is_dir():
        return []

    keep = {hf_repo_cache_name(repo) for repo in hf_repo_refs(item)}
    removed = []
    for base in (cache_dir, cache_dir / "hub"):
        if not base.exists() or not base.is_dir():
            continue
        for child in base.iterdir():
            if not child.is_dir() or not child.name.startswith("models--"):
                continue
            if child.name in keep:
                continue
            shutil.rmtree(child)
            removed.append(repo_id_from_cache_name(child.name) or str(child))
    return removed


def ensure_inside_hf_cache(path):
    base = HF_CACHE_BASE.resolve()
    target = path.resolve()
    if target == base or base not in target.parents:
        raise RuntimeError(f"Ungueltiger Cache-Pfad: {target}")


def delete_config(name):
    cfg = load_config()
    cfg["containers"] = [c for c in cfg.get("containers", []) if c.get("name") != name]
    save_config(cfg)


def set_container_notify(name, enabled):
    cfg = load_config()
    found = False
    for item in cfg.get("containers", []):
        if item.get("name") == name:
            item["notify"] = bool(enabled)
            found = True
            break
    if not found:
        raise RuntimeError("Container-Konfiguration nicht gefunden")
    save_config(cfg)
    return bool(enabled)


def sync_container_restart_policy(item):
    name = item.get("name", "")
    if not name or not container_exists(name):
        return
    policy = "unless-stopped" if item.get("autostart") else "no"
    run(["docker", "update", "--restart", policy, name])


def default_image(profile, machine=None):
    if profile == "rocm":
        return "vllm/vllm-openai-rocm:latest"
    if profile == "xpu":
        return "vllm/vllm-openai-xpu:latest"
    if profile == "cpu":
        arch = machine or os.uname().machine
        if arch in ("aarch64", "arm64"):
            return "vllm/vllm-openai-cpu:latest-arm64"
        return "vllm/vllm-openai-cpu:latest-x86_64"
    return DEFAULT_IMAGE


def normalize_mirror_endpoint(value):
    value = value.strip()
    error = "Bitte die HTTPS-Adresse des Mirrors angeben, z. B. nas.example.lan:49003."
    try:
        parsed = urllib.parse.urlsplit(value if "://" in value else "https://" + value)
        hostname, port = parsed.hostname, parsed.port
    except ValueError as exc:
        raise ValueError(error) from exc
    if (parsed.scheme != "https" or not hostname or any(char.isspace() or ord(char) < 32 for char in value)
            or any(char in value for char in "\\?#") or parsed.path not in ("", "/") or port == 0
            or not re.fullmatch(r"(?:[a-zA-Z0-9.-]+|\[[0-9a-fA-F:.]+\])(?::[0-9]+)?", parsed.netloc)):
        raise ValueError(error)
    if ":" in hostname:
        hostname = f"[{hostname}]"
    return f"https://{hostname}:{port}" if port and port != 443 else f"https://{hostname}"


def validate_container(data, old_name=None, old_item=None):
    item = {
        "name": str(data.get("name", "")).strip(),
        "profile": str(data.get("profile", "nvidia")).strip() or "nvidia",
        "model_format": str(data.get("model_format", "hf")).strip() or "hf",
        "image": str(data.get("image", "")).strip(),
        "model": str(data.get("model", DEFAULT_MODEL)).strip() or DEFAULT_MODEL,
        "gguf_repo": str(data.get("gguf_repo", "")).strip(),
        "gguf_file": str(data.get("gguf_file", "")).strip(),
        "gguf_url": str(data.get("gguf_url", "")).strip(),
        "tokenizer": str(data.get("tokenizer", "")).strip(),
        "hf_config_path": str(data.get("hf_config_path", "")).strip(),
        "port": int(data.get("port", 8000)),
        "hf_token": str(data.get("hf_token", "")),
        "extra_args": str(data.get("extra_args", "")),
        "docker_extra_args": str(data.get("docker_extra_args", "")),
        "autostart": bool(data.get("autostart", False)),
        "notify": bool(data.get("notify", False)),
    }
    if not NAME_RE.match(item["name"]):
        raise ValueError("Container-Name: 2-64 Zeichen, erlaubt A-Z a-z 0-9 _ . -")
    if item["profile"] not in ("nvidia", "rocm", "xpu", "cpu"):
        raise ValueError("Unbekanntes Profil")
    if item["model_format"] not in ("hf", "hf_mirror", "gguf"):
        raise ValueError("Unbekanntes Modellformat")
    if item["model_format"] == "hf_mirror":
        item["mirror_endpoint"] = normalize_mirror_endpoint(str(data.get("mirror_endpoint") or ""))
        ca_path = str(data.get("mirror_ca_path") or "").strip()
        if ca_path and (not ca_path.startswith("/") or re.search(r'[,\x00-\x1f"]', ca_path)):
            raise ValueError("Bitte einen absoluten Linux-Pfad zur CA-Datei auf dem Docker-Host angeben.")
        item["mirror_ca_path"] = ca_path
    # A saved token follows its original Hub. Re-enter it when changing origins.
    if not item["hf_token"] and old_item and item.get("mirror_endpoint") == old_item.get("mirror_endpoint"):
        item["hf_token"] = old_item.get("hf_token", "")
    if item["model_format"] == "hf_mirror" and not re.fullmatch(r"hfm_[a-zA-Z0-9_-]+", item["hf_token"]):
        raise ValueError("Bitte einen Mirror-Token aus „Mein Konto“ (hfm_…) für diese Adresse eingeben.")
    if item["model_format"] == "gguf":
        if not item["gguf_url"] and not (item["gguf_repo"] and item["gguf_file"]) and not item["gguf_file"].startswith("/"):
            raise ValueError("GGUF braucht entweder Repo + konkrete .gguf Datei, eine GGUF-URL oder einen lokalen .gguf Pfad.")
        if not item["tokenizer"]:
            raise ValueError("GGUF braucht einen Tokenizer/Base-Model-Pfad, z.B. Qwen/Qwen3-32B.")
    if not item["image"]:
        item["image"] = default_image(item["profile"])
    if item["port"] < 1 or item["port"] > 65535:
        raise ValueError("Port muss zwischen 1 und 65535 liegen")
    ensure_port_free(item["port"], item["name"] if old_name is None else old_name)
    return item


def configured_port_users(port, except_name=None):
    users = []
    for item in list_configured():
        if item.get("name") != except_name and int(item.get("port", 0)) == int(port):
            users.append(item.get("name"))
    return users


def host_ports_in_use():
    ports = set()
    if shutil.which("ss"):
        proc = run(["ss", "-ltnH"])
        for line in proc.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 4:
                addr = parts[3]
                if ":" in addr:
                    try:
                        ports.add(int(addr.rsplit(":", 1)[1]))
                    except ValueError:
                        pass
    return ports


def docker_container_port(name):
    proc = run(["docker", "port", name, "8000/tcp"])
    if proc.returncode != 0:
        return None
    text = proc.stdout.strip().splitlines()
    if not text:
        return None
    try:
        return int(text[0].rsplit(":", 1)[1])
    except ValueError:
        return None


def ensure_port_free(port, except_name=None):
    users = configured_port_users(port, except_name)
    if users:
        raise ValueError(f"Port {port} ist bereits in der GUI vergeben: {', '.join(users)}")
    if port in host_ports_in_use():
        if except_name and docker_container_port(except_name) == int(port):
            return
        raise ValueError(f"Port {port} ist bereits auf dem Host belegt")


def container_exists(name):
    if not docker_available():
        return False
    proc = run(["docker", "inspect", name])
    return proc.returncode == 0


def container_running(name):
    if not docker_available():
        return False
    proc = run(["docker", "inspect", "-f", "{{.State.Running}}", name])
    return proc.returncode == 0 and proc.stdout.strip() == "true"


def container_exit_summary(name):
    if not docker_available() or not container_exists(name):
        return "Container fehlt"
    template = "{{.State.ExitCode}}|{{.State.OOMKilled}}|{{.State.Error}}|{{.State.FinishedAt}}"
    proc = run(["docker", "inspect", "-f", template, name])
    if proc.returncode != 0:
        return "Container ist nicht erreichbar"
    exit_code, oom, error, finished = (proc.stdout.strip().split("|") + ["", "", "", ""])[:4]
    parts = [f"ExitCode={exit_code or 'unbekannt'}"]
    if oom == "true":
        parts.append("OOMKilled=true")
    if error:
        parts.append(f"Error={error}")
    if finished and not finished.startswith("0001-"):
        parts.append(f"FinishedAt={finished}")
    return ", ".join(parts)


def container_labels(name):
    proc = run(["docker", "inspect", "-f", "{{json .Config.Labels}}", name])
    if proc.returncode != 0:
        return {}
    try:
        return json.loads(proc.stdout.strip() or "{}") or {}
    except Exception:
        return {}


def container_hf_token(name):
    proc = run(["docker", "inspect", "-f", "{{range .Config.Env}}{{println .}}{{end}}", name])
    if proc.returncode != 0:
        return ""
    for line in proc.stdout.splitlines():
        if line.startswith("HF_TOKEN="):
            return line.split("=", 1)[1]
    return ""


def docker_container_image(name):
    proc = run(["docker", "inspect", "-f", "{{.Config.Image}}", name])
    return proc.stdout.strip() if proc.returncode == 0 else ""


def docker_container_restart_policy(name):
    proc = run(["docker", "inspect", "-f", "{{.HostConfig.RestartPolicy.Name}}", name])
    return proc.stdout.strip() if proc.returncode == 0 else ""


def docker_container_ports(name):
    proc = run(["docker", "port", name])
    if proc.returncode != 0:
        return {"label": "", "first_port": 0}
    labels = []
    first_port = 0
    for line in proc.stdout.splitlines():
        if "->" not in line:
            continue
        container_port, host = [part.strip() for part in line.split("->", 1)]
        host_port = 0
        if ":" in host:
            try:
                host_port = int(host.rsplit(":", 1)[1])
            except ValueError:
                host_port = 0
        if not first_port and host_port:
            first_port = host_port
        labels.append(f"{host_port}:{container_port}" if host_port else container_port)
    return {"label": ", ".join(labels), "first_port": first_port}


def docker_container_names():
    if not docker_available():
        return []
    proc = run(["docker", "ps", "-a", "--format", "{{.Names}}"])
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def container_runtime_current(name, item):
    return (
        container_labels(name).get("ai.vllm.webgui.config") == config_hash(item)
        and container_hf_token(name) == item.get("hf_token", "")
    )


def config_hash(item):
    keys = [
        "profile",
        "model_format",
        "image",
        "model",
        "gguf_repo",
        "gguf_file",
        "gguf_url",
        "tokenizer",
        "hf_config_path",
        "port",
        "extra_args",
        "docker_extra_args",
        "autostart",
    ]
    if item.get("model_format") == "hf_mirror":
        keys += ["mirror_endpoint", "mirror_ca_path"]
    payload = json.dumps({"runner_version": RUNNER_VERSION, **{k: item.get(k) for k in keys}}, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def docker_info_runtimes():
    proc = run(["docker", "info", "--format", "{{json .Runtimes}}"])
    return proc.stdout if proc.returncode == 0 else ""


def human_size(num):
    units = ["B", "KB", "MB", "GB", "TB"]
    value = float(num)
    for unit in units:
        if value < 1000 or unit == units[-1]:
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} {unit}"
        value /= 1000
    return f"{value:.1f} TB"


def path_size_bytes(path, seen_files=None, allowed_root=None):
    path = Path(path)
    if not path.exists():
        return 0
    seen_files = seen_files if seen_files is not None else set()
    if allowed_root is not None:
        root = Path(allowed_root).resolve()
        resolved_path = path.resolve()
        if resolved_path != root and root not in resolved_path.parents:
            return 0

    def file_size(file_stat):
        key = (file_stat.st_dev, file_stat.st_ino)
        if not stat.S_ISREG(file_stat.st_mode) or key in seen_files:
            return 0
        seen_files.add(key)
        return file_stat.st_size

    if path.is_file():
        try:
            return file_size(path.stat())
        except OSError:
            return 0
    total = 0
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            target = Path(entry.path).resolve(strict=True)
                            if allowed_root is not None and target != root and root not in target.parents:
                                continue
                            total += file_size(target.stat())
                        elif entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += file_size(entry.stat(follow_symlinks=False))
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def model_cache_paths(item):
    cache_dir = model_cache_dir(item)
    if item.get("model_format") == "gguf":
        gguf_file = item.get("gguf_file", "").strip()
        gguf_url = item.get("gguf_url", "").strip()
        gguf_repo = item.get("gguf_repo", "").strip()
        if gguf_file.startswith("/"):
            return split_gguf_paths(Path(gguf_file))
        if gguf_url:
            return [cache_dir / "gguf" / name for name in split_gguf_filenames(filename_from_url(gguf_url))]
        if gguf_repo and gguf_file.lower().endswith(".gguf"):
            return [cache_dir / "gguf" / name for name in split_gguf_filenames(Path(gguf_file).name)]
        if gguf_repo:
            return [
                cache_dir / "hub" / hf_repo_cache_name(gguf_repo),
                cache_dir / hf_repo_cache_name(gguf_repo),
            ]
        return [cache_dir / "gguf"]
    repo = item.get("model", "").strip()
    if is_hf_repo_id(repo):
        return [
            cache_dir / "hub" / hf_repo_cache_name(repo),
            cache_dir / hf_repo_cache_name(repo),
        ]
    return []


def model_size_for(item):
    total = 0
    seen_files = set()
    for path in model_cache_paths(item):
        allowed_root = None if item.get("model_format") == "gguf" and item.get("gguf_file", "").startswith("/") else HF_CACHE_BASE / item["name"]
        total += path_size_bytes(path, seen_files, allowed_root)
    return total


def hf_resolve_url(repo, filename):
    clean_file = filename.lstrip("/")
    quoted_file = urllib.parse.quote(clean_file, safe="/")
    return f"https://huggingface.co/{repo}/resolve/main/{quoted_file}"


def split_gguf_filenames(filename):
    name = Path(filename).name
    match = SPLIT_GGUF_RE.match(name)
    if not match:
        return [name]
    total = int(match.group("total"))
    index_width = len(match.group("index"))
    total_text = match.group("total")
    return [
        f"{match.group('prefix')}{str(index).zfill(index_width)}-of-{total_text}{match.group('suffix')}"
        for index in range(1, total + 1)
    ]


def split_gguf_paths(path):
    return [path.with_name(name) for name in split_gguf_filenames(path.name)]


def gguf_sort_key(path):
    name = Path(path).name
    match = SPLIT_GGUF_RE.match(name)
    if match:
        return (match.group("prefix").lower(), int(match.group("index")), name.lower())
    return (name.lower(), 0, name.lower())


def cached_quant_gguf_files(cache_dir, repo, quant):
    repo_dir = cache_dir / "hub" / hf_repo_cache_name(repo)
    snapshots_dir = repo_dir / "snapshots"
    if not snapshots_dir.exists():
        return []

    quant_lower = quant.lower()
    matches = []
    for path in snapshots_dir.rglob("*.gguf"):
        rel_parts = [part.lower() for part in path.relative_to(snapshots_dir).parts]
        if quant_lower in path.name.lower() or quant_lower in rel_parts:
            matches.append(path)
    return sorted(matches, key=gguf_sort_key)


def materialize_gguf_files(job_id, source_paths, cache_dir):
    if not source_paths:
        return ""
    gguf_dir = cache_dir / "gguf"
    gguf_dir.mkdir(parents=True, exist_ok=True)
    first_name = Path(source_paths[0]).name
    for source in source_paths:
        source = Path(source)
        source_real = source.resolve()
        dest = gguf_dir / source.name
        if dest.exists() and dest.stat().st_size == source_real.stat().st_size:
            append_job(job_id, f"GGUF Datei bereits bereitgestellt: {dest}")
            continue
        if dest.exists():
            dest.unlink()
        try:
            os.link(source_real, dest)
        except OSError:
            shutil.copy2(source_real, dest)
        append_job(job_id, f"GGUF Datei bereitgestellt: {dest}")
    return f"/root/.cache/huggingface/gguf/{first_name}"


def sibling_url(url, filename):
    parsed = urllib.parse.urlparse(url)
    path = Path(urllib.parse.unquote(parsed.path))
    sibling_path = str(path.with_name(filename))
    return urllib.parse.urlunparse(parsed._replace(path=urllib.parse.quote(sibling_path, safe="/")))


def filename_from_url(url):
    parsed = urllib.parse.urlparse(url)
    name = Path(urllib.parse.unquote(parsed.path)).name
    if not name:
        raise ValueError("Aus der GGUF-URL konnte kein Dateiname erkannt werden.")
    return name


def download_file(job_id, url, dest, hf_token=""):
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        append_job(job_id, f"GGUF Datei bereits vorhanden: {dest}")
        return

    tmp = dest.with_name(dest.name + ".part")
    request = urllib.request.Request(url)
    if hf_token:
        request.add_header("Authorization", f"Bearer {hf_token}")
    append_job(job_id, f"GGUF Download: {url}")

    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            total = int(response.headers.get("Content-Length") or 0)
            downloaded = 0
            last_report = 0.0
            with tmp.open("wb") as handle:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    handle.write(chunk)
                    downloaded += len(chunk)
                    now = time.time()
                    if now - last_report >= 1.0:
                        last_report = now
                        if total:
                            percent = downloaded / total * 100
                            append_job(job_id, f"GGUF Download: {percent:.1f}% {human_size(downloaded)} / {human_size(total)}")
                        else:
                            append_job(job_id, f"GGUF Download: {human_size(downloaded)}")
        tmp.replace(dest)
        append_job(job_id, f"GGUF Download fertig: {dest}")
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def prepare_gguf_model(job_id, item):
    gguf_file = item.get("gguf_file", "").strip()
    gguf_url = item.get("gguf_url", "").strip()
    gguf_repo = item.get("gguf_repo", "").strip()
    cache_dir = HF_CACHE_BASE / item["name"]
    local_mounts = []

    if gguf_file.startswith("/"):
        host_path = Path(gguf_file)
        if not host_path.exists() or not host_path.is_file():
            raise RuntimeError(f"Lokale GGUF-Datei nicht gefunden: {host_path}")
        missing_parts = [path for path in split_gguf_paths(host_path) if not path.exists()]
        if missing_parts:
            raise RuntimeError("Lokale GGUF-Split-Dateien fehlen: " + ", ".join(str(path) for path in missing_parts))
        container_dir = "/models/gguf-local"
        local_mounts.append(f"{host_path.parent}:{container_dir}:ro")
        return f"{container_dir}/{host_path.name}", local_mounts

    if gguf_url:
        filename = filename_from_url(gguf_url)
        for name in split_gguf_filenames(filename):
            dest = cache_dir / "gguf" / name
            download_file(job_id, sibling_url(gguf_url, name), dest, item.get("hf_token", ""))
        return f"/root/.cache/huggingface/gguf/{filename}", local_mounts

    if gguf_repo and gguf_file.lower().endswith(".gguf"):
        filename = Path(gguf_file).name
        parent = str(Path(gguf_file).parent)
        parent = "" if parent == "." else parent.strip("/")
        for name in split_gguf_filenames(filename):
            repo_file = f"{parent}/{name}" if parent else name
            dest = cache_dir / "gguf" / name
            download_file(job_id, hf_resolve_url(gguf_repo, repo_file), dest, item.get("hf_token", ""))
        return f"/root/.cache/huggingface/gguf/{filename}", local_mounts

    if gguf_repo and gguf_file:
        cached_files = cached_quant_gguf_files(cache_dir, gguf_repo, gguf_file)
        if cached_files:
            append_job(job_id, f"GGUF Quantisierung lokal gefunden: {gguf_file} ({len(cached_files)} Datei(en))")
            return materialize_gguf_files(job_id, cached_files, cache_dir), local_mounts
        append_job(job_id, f"GGUF Hugging-Face Direktformat: {gguf_repo}:{gguf_file}")
        append_job(job_id, "Hinweis: Wenn das Plugin danach Dateien in snapshots/<hash>/<quant>/ findet, aber nicht startet, Container erneut starten; die WebGUI nutzt dann den lokalen Cache direkt.")
        return f"{gguf_repo}:{gguf_file}", local_mounts

    raise RuntimeError("GGUF-Konfiguration unvollstaendig.")


def prepare_model(job_id, item):
    if item.get("model_format") == "gguf":
        return prepare_gguf_model(job_id, item)
    return item["model"], []


def write_gguf_patch_script(cache_dir):
    patch_script = cache_dir / "vllm-gguf-patch.py"
    patch_script.write_text(
        """#!/usr/bin/env python3
import pathlib
import re

import vllm_gguf_plugin.weights_adapter.default as default_adapter


path = pathlib.Path(default_adapter.__file__)
source = path.read_text()
before = source

if "_vllm_webgui_qwen35_text_config_patch" not in source:
    source = re.sub(
        r"(text_config = config\\.get_text_config\\(\\)\\n)",
        r"\\1"
        "        # _vllm_webgui_qwen35_text_config_patch\\n"
        "        if getattr(config, \\"model_type\\", None) == \\"qwen3_5\\":\\n"
        "            for _key, _value in text_config.to_dict().items():\\n"
        "                if not hasattr(config, _key):\\n"
        "                    setattr(config, _key, _value)\\n"
        "            if hasattr(config, \\"vision_config\\"):\\n"
        "                config.vision_config = None\\n",
        source,
        count=1,
    )

source = re.sub(
    r"is_multimodal = \\(\\n\\s+hasattr\\(config, \\"vision_config\\"\\)",
    "is_multimodal = (\\n"
    "            model_type != \\"qwen3_5\\"\\n"
    "            and hasattr(config, \\"vision_config\\")",
    source,
    count=1,
)

needle = 'if model_type == "gemma3_text":\\n            model_type = "gemma3"'
patch = needle + '\\n        if model_type == "qwen3_5":\\n            model_type = "qwen3"'
if 'if model_type == "qwen3_5"' not in source:
    source = source.replace(needle, patch)

path.write_text(source)
print("GGUF plugin patch:", "applied" if source != before else "already-present-or-not-matched")
""",
        encoding="utf-8",
    )
    os.chmod(patch_script, 0o755)
    return patch_script


def build_run_args(item, model_arg=None, extra_mounts=None):
    cache_dir = model_cache_dir(item)
    cache_dir.mkdir(parents=True, exist_ok=True)
    if item.get("model_format") == "gguf":
        write_gguf_patch_script(cache_dir)
    restart_policy = "unless-stopped" if item.get("autostart") else "no"
    model_arg = model_arg or item["model"]
    extra_mounts = extra_mounts or []
    args = [
        "docker", "run", "-d",
        "--name", item["name"],
        "--restart", restart_policy,
        "-p", f"0.0.0.0:{item['port']}:8000",
        "--ipc=host",
        "-v", f"{cache_dir}:/root/.cache/huggingface",
        "--label", "ai.vllm.webgui=1",
        "--label", f"ai.vllm.webgui.config={config_hash(item)}",
    ]
    if item.get("model_format") != "hf_mirror":
        args += ["--env", "HF_TOKEN"]
    for mount in extra_mounts:
        args += ["-v", mount]
    if item.get("model_format") == "gguf":
        args += ["--entrypoint", "/bin/bash"]
    profile = item.get("profile", "nvidia")
    if profile == "nvidia":
        if '"nvidia"' in docker_info_runtimes():
            args += ["--runtime", "nvidia"]
        args += ["--gpus", "all"]
    elif profile == "rocm":
        args += ["--group-add=video", "--cap-add=SYS_PTRACE", "--security-opt", "seccomp=unconfined", "--device", "/dev/kfd", "--device", "/dev/dri"]
    elif profile == "xpu":
        args += ["--device", "/dev/dri", "--group-add=render"]
    elif profile == "cpu":
        args += ["--security-opt", "seccomp=unconfined", "--cap-add", "SYS_NICE", "--shm-size=4g", "--env", "VLLM_CPU_KVCACHE_SPACE=4"]
    if item.get("docker_extra_args"):
        args += shlex.split(item["docker_extra_args"])
    if item.get("model_format") == "hf_mirror":
        args += ["--env", "HF_TOKEN", "--env", f"HF_ENDPOINT={item['mirror_endpoint']}"]
        ca_path = item.get("mirror_ca_path")
        if ca_path:
            mounted_ca = "/etc/ssl/certs/huggingface-mirror-ca.pem"
            args += [
                "--mount", f"type=bind,source={ca_path},target={mounted_ca},readonly",
                "--env", f"SSL_CERT_FILE={mounted_ca}",
                "--env", f"REQUESTS_CA_BUNDLE={mounted_ca}",
            ]
    args.append(item["image"])
    if item.get("model_format") == "gguf":
        install_and_serve = (
            "if command -v uv >/dev/null 2>&1; then "
            "uv pip install --system --upgrade vllm-gguf-plugin || uv pip install --upgrade vllm-gguf-plugin; "
            "else python3 -m pip install --upgrade vllm-gguf-plugin; fi; "
            "python3 /root/.cache/huggingface/vllm-gguf-patch.py; "
            "model_arg=\"$1\"; "
            "if printf '%s' \"$model_arg\" | grep -Eq '^[^/]+/[^:]+:[^:]+$'; then "
            "repo=\"${model_arg%%:*}\"; quant=\"${model_arg#*:}\"; repo_cache=\"models--${repo//\\//--}\"; "
            "snapshots=\"/root/.cache/huggingface/hub/$repo_cache/snapshots\"; "
            "if [ -d \"$snapshots\" ]; then "
            "found=\"$(find -L \"$snapshots\" -type f -name '*.gguf' | awk -v q=\"/$quant/\" -v q2=\"$quant\" 'index(tolower($0), tolower(q)) || index(tolower($0), tolower(q2)) { print; exit }')\"; "
            "if [ -n \"$found\" ]; then "
            "echo \"GGUF cache preflight: using local file $found\"; "
            "shift; set -- \"$found\" \"$@\"; "
            "else echo \"GGUF cache preflight: no local file for $model_arg in $snapshots\"; fi; "
            "else echo \"GGUF cache preflight: snapshots not found: $snapshots\"; fi; "
            "fi; "
            "exec vllm serve \"$@\""
        )
        args += [
            "-lc",
            install_and_serve,
            "vllm-gguf",
            model_arg,
            "--tokenizer",
            item["tokenizer"],
            "--served-model-name",
            item["model"],
        ]
        if item.get("hf_config_path"):
            args += ["--hf-config-path", item["hf_config_path"]]
    else:
        args.append(model_arg)
    if item.get("extra_args"):
        args += shlex.split(item["extra_args"])
    return args


def set_job(job_id, **kwargs):
    with jobs_lock:
        job = jobs.setdefault(job_id, {"id": job_id, "log": []})
        job.update(kwargs)
        return job


def append_job(job_id, line):
    with jobs_lock:
        job = jobs.setdefault(job_id, {"id": job_id, "log": []})
        job.setdefault("log", []).append(line.rstrip())
        job["log"] = job["log"][-500:]


def start_background(label, target, *args):
    job_id = str(uuid.uuid4())
    set_job(job_id, label=label, status="running", started=time.time())
    thread = threading.Thread(target=run_job, args=(job_id, target, args), daemon=True)
    thread.start()
    return job_id


def run_job(job_id, target, args):
    try:
        target(job_id, *args)
        set_job(job_id, status="done", finished=time.time())
    except Exception as exc:
        append_job(job_id, f"FEHLER: {exc}")
        set_job(job_id, status="error", error=str(exc), finished=time.time())


def stream_command(job_id, cmd, *, env=None):
    append_job(job_id, "$ " + " ".join(shlex.quote(x) for x in cmd))
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
    assert proc.stdout is not None
    for line in proc.stdout:
        append_job(job_id, line)
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"Command failed ({rc}): {' '.join(cmd)}")


def start_notification_enabled(item):
    if not item.get("notify"):
        return False
    settings = load_ui_settings()
    notifications = settings.get("notifications", {})
    for kind in ("ntfy", "email", "telegram"):
        cfg = notifications.get(kind, {})
        if notification_configured(kind, settings) and notification_monitor_enabled(cfg, "start"):
            return True
    return False


def wait_for_api_ready(job_id, item):
    name = item["name"]
    url = api_models_url(item)
    timeout = max(0, START_NOTIFICATION_API_TIMEOUT)
    deadline = time.time() + timeout
    append_job(job_id, f"Warte auf API bereit fuer Start-Benachrichtigung: {url}")
    while True:
        if container_running(name) and api_status_ready(item):
            record_api_ready(name)
            append_job(job_id, f"API bereit: {url}")
            return True
        if not container_running(name):
            append_job(job_id, "Start-Benachrichtigung nicht gesendet: Container laeuft nicht mehr.")
            return False
        if time.time() >= deadline:
            append_job(job_id, f"Start-Benachrichtigung nicht gesendet: API nach {timeout}s nicht bereit.")
            return False
        time.sleep(2)


def notify_container_start_when_ready(job_id, name, item):
    if not start_notification_enabled(item):
        return
    if wait_for_api_ready(job_id, item):
        notify_container_event(name, "start", "Start Container", item, job_id, api_ready=True)


def job_start_container(job_id, name):
    item = find_config(name)
    if not item:
        if not container_exists(name):
            raise RuntimeError("Container-Konfiguration nicht gefunden")
        if container_running(name):
            append_job(job_id, "Externer Container laeuft bereits.")
            return
        stream_command(job_id, ["docker", "start", name])
        append_job(job_id, "Externer Container wurde gestartet.")
        return
    ensure_port_free(item["port"], name)
    exists_before = container_exists(name)
    runtime_current = exists_before and container_runtime_current(name, item)
    already_ready = runtime_current and container_running(name) and api_status_ready(item)
    if not already_ready:
        record_start_attempt(name, "restart" if runtime_current else "cold")
    if exists_before:
        if runtime_current:
            stream_command(job_id, ["docker", "update", "--restart", "unless-stopped" if item.get("autostart") else "no", name])
            if not container_running(name):
                stream_command(job_id, ["docker", "start", name])
            append_job(job_id, "Container existierte bereits und wurde gestartet.")
            notify_container_start_when_ready(job_id, name, item)
            return
        if container_hf_token(name) != item.get("hf_token", ""):
            append_job(job_id, "HF_TOKEN hat sich geaendert oder wurde wiederhergestellt. Container wird neu erstellt.")
        stream_command(job_id, ["docker", "rm", "-f", name])
    stream_command(job_id, ["docker", "pull", item["image"]])
    model_arg, extra_mounts = prepare_model(job_id, item)
    stream_command(job_id, build_run_args(item, model_arg, extra_mounts),
                   env={**os.environ, "HF_TOKEN": item.get("hf_token", "")})
    append_job(job_id, f"OpenAI Base URL: {api_base_url(item)}")
    notify_container_start_when_ready(job_id, name, item)


def job_stop_container(job_id, name):
    mark_expected_stop(name)
    finalize_runtime_tracking(name)
    if container_exists(name):
        stream_command(job_id, ["docker", "stop", name])
        clear_start_attempt(name)
        append_job(job_id, "Container gestoppt. Modell ist aus VRAM entladen.")
        item = find_config(name)
        notify_container_event(name, "stop", "Stop Container", item, job_id)
    else:
        append_job(job_id, "Container existiert nicht.")


def job_remove_container(job_id, name, remove_cache=False):
    mark_expected_stop(name)
    finalize_runtime_tracking(name)
    if container_exists(name):
        stream_command(job_id, ["docker", "rm", "-f", name])
    clear_start_attempt(name)
    delete_config(name)
    if remove_cache:
        cache_dir = HF_CACHE_BASE / name
        if cache_dir.exists() and cache_dir.is_dir():
            ensure_inside_hf_cache(cache_dir)
            shutil.rmtree(cache_dir)
            append_job(job_id, f"Cache geloescht: {cache_dir}")


def job_clear_model_cache(job_id, name):
    item = find_config(name)
    if not item:
        raise RuntimeError("Container-Konfiguration nicht gefunden")
    if container_running(name):
        append_job(job_id, "Container laeuft. Stoppe Container, damit Modell/VRAM freigegeben wird.")
        mark_expected_stop(name)
        stream_command(job_id, ["docker", "stop", name])
    cache_dir = model_cache_dir(item)
    if not cache_dir.exists():
        append_job(job_id, f"Kein Cache vorhanden: {cache_dir}")
        return
    if not cache_dir.is_dir():
        raise RuntimeError(f"Cache-Pfad ist kein Ordner: {cache_dir}")
    ensure_inside_hf_cache(cache_dir)
    removed = []
    for child in cache_dir.iterdir():
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
        removed.append(child.name)
    if removed:
        append_job(job_id, f"Hugging-Face-Modellcache geloescht: {cache_dir}")
        for name_part in removed:
            append_job(job_id, f"geloescht: {name_part}")
    else:
        append_job(job_id, f"Cache war bereits leer: {cache_dir}")


def job_unload_container(job_id, name):
    job_stop_container(job_id, name)


def job_repair_nvidia(job_id):
    if not nvidia_smi_ok():
        raise RuntimeError("nvidia-smi funktioniert nicht. Erst NVIDIA-Treiber reparieren.")
    stream_command(job_id, ["apt-get", "install", "-y", "ca-certificates", "curl", "gnupg2"])
    stream_command(job_id, ["bash", "-lc", "curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg"])
    stream_command(job_id, ["bash", "-lc", "curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' > /etc/apt/sources.list.d/nvidia-container-toolkit.list"])
    stream_command(job_id, ["apt-get", "update"])
    stream_command(job_id, ["apt-get", "install", "-y", "nvidia-container-toolkit"])
    stream_command(job_id, ["nvidia-ctk", "runtime", "configure", "--runtime=docker"])
    stream_command(job_id, ["systemctl", "restart", "docker"])
    run(["install", "-d", "-m", "0755", "/var/run/cdi"])
    stream_command(job_id, ["nvidia-ctk", "cdi", "generate", "--output=/var/run/cdi/nvidia.yaml"])
    append_job(job_id, "NVIDIA Docker Runtime repariert.")


def local_ip():
    proc = run(["hostname", "-I"])
    return (proc.stdout.strip().split() or ["127.0.0.1"])[0]


def api_base_url(item):
    return f"http://{local_ip()}:{item['port']}/v1"


def api_models_url(item):
    return f"{api_base_url(item)}/models"


def read_cpu_sample():
    try:
        first = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0]
        parts = [int(value) for value in first.split()[1:]]
    except Exception:
        return None
    idle = parts[3] + (parts[4] if len(parts) > 4 else 0)
    total = sum(parts)
    return total, idle


def cpu_percent():
    global last_cpu_sample
    sample = read_cpu_sample()
    if not sample:
        return 0
    with cpu_lock:
        previous = last_cpu_sample
        last_cpu_sample = sample
    if not previous:
        return 0
    total_delta = sample[0] - previous[0]
    idle_delta = sample[1] - previous[1]
    if total_delta <= 0:
        return 0
    return round(max(0, min(100, (1 - idle_delta / total_delta) * 100)), 1)


def memory_status():
    values = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            key, raw = line.split(":", 1)
            values[key] = int(raw.strip().split()[0]) * 1024
    except Exception:
        return {"percent": 0, "used": 0, "total": 0}
    total = values.get("MemTotal", 0)
    available = values.get("MemAvailable", 0)
    used = max(0, total - available)
    percent = round(used / total * 100, 1) if total else 0
    return {"percent": percent, "used": used, "total": total}


def cpu_temperature_status(source="auto"):
    zones = []
    for zone in sorted(THERMAL_CLASS_DIR.glob("thermal_zone[0-9]*"), key=lambda path: int(path.name[12:]) if path.name[12:].isdigit() else -1):
        if not re.fullmatch(r"thermal_zone\d+", zone.name):
            continue
        try:
            sensor_type = (zone / "type").read_text(encoding="utf-8").strip()
            temperature = int((zone / "temp").read_text(encoding="utf-8").strip()) / 1000
        except (OSError, ValueError):
            continue
        if not -40 <= temperature <= 200:
            continue
        zones.append({"id": zone.name, "type": sensor_type or zone.name, "temp": round(temperature, 1)})

    selected = None
    if source == "auto":
        for pattern in (r"x86_pkg_temp|coretemp|k10temp|cpu[_-]?thermal|soc[_-]?thermal", r"acpitz"):
            selected = next((zone for zone in zones if re.search(pattern, zone["type"], re.IGNORECASE)), None)
            if selected:
                break
    else:
        selected = next((zone for zone in zones if zone["id"] == source), None)
    return {
        "available": selected is not None,
        "source": selected["id"] if selected else None,
        "temp": selected["temp"] if selected else None,
        "zones": zones,
    }


def gpu_status():
    missing = {
        "available": False,
        "name": "",
        "nvidia_smi_version": "",
        "driver_version": "",
        "cuda_version": "",
        "gpu_percent": 0,
        "vram_percent": 0,
        "vram_used": 0,
        "vram_total": 0,
        "temp": None,
        "power_available": False,
        "power_draw": None,
        "power_limit": None,
        "power_requested_limit": None,
        "power_default_limit": None,
        "power_min_limit": None,
        "power_max_limit": None,
        "power_percent": 0,
    }
    if shutil.which("nvidia-smi") is None:
        return missing
    query = "name,utilization.gpu,memory.used,memory.total,temperature.gpu"
    proc = run(["nvidia-smi", f"--query-gpu={query}", "--format=csv,noheader,nounits"], timeout=4)
    if proc.returncode != 0 or not proc.stdout.strip():
        return missing
    try:
        values = [part.strip() for part in proc.stdout.splitlines()[0].split(",")]
        name = values[0]
        gpu = float(values[1])
        used = int(float(values[2])) * 1024 * 1024
        total = int(float(values[3])) * 1024 * 1024
        temp = int(float(values[4]))
    except Exception:
        return missing
    power = gpu_power_status()
    versions = nvidia_versions()
    return {
        "available": True,
        "name": name,
        **versions,
        "gpu_percent": round(max(0, min(100, gpu)), 1),
        "vram_percent": round(used / total * 100, 1) if total else 0,
        "vram_used": used,
        "vram_total": total,
        "temp": temp,
        **power,
    }


def gpu_power_status():
    empty = {
        "power_available": False,
        "power_draw": None,
        "power_limit": None,
        "power_requested_limit": None,
        "power_default_limit": None,
        "power_min_limit": None,
        "power_max_limit": None,
        "power_percent": 0,
        "persistence_mode": False,
    }
    if shutil.which("nvidia-smi") is None:
        return empty
    proc = run(["nvidia-smi", "-q", "-d", "POWER"], timeout=5)
    if proc.returncode != 0:
        return empty
    values = {}
    for line in proc.stdout.splitlines():
        if ":" not in line:
            continue
        key, raw_value = line.split(":", 1)
        key = key.strip()
        raw_value = raw_value.strip()
        if key in {
            "Instantaneous Power Draw",
            "Average Power Draw",
            "Current Power Limit",
            "Requested Power Limit",
            "Default Power Limit",
            "Min Power Limit",
            "Max Power Limit",
        }:
            values.setdefault(key, parse_watts(raw_value))
    draw = values.get("Instantaneous Power Draw")
    if draw is None:
        draw = values.get("Average Power Draw")
    limit = values.get("Current Power Limit")
    percent = round(draw / limit * 100, 1) if draw is not None and limit else 0
    persistence_proc = run(["nvidia-smi", "-i", "0", "--query-gpu=persistence_mode", "--format=csv,noheader,nounits"], timeout=4)
    persistence_text = (persistence_proc.stdout or "").strip().splitlines()
    persistence_mode = bool(persistence_text and persistence_text[0].strip().lower() in {"enabled", "1", "on", "yes", "true"})
    return {
        "power_available": draw is not None or limit is not None,
        "power_draw": draw,
        "power_limit": limit,
        "power_requested_limit": values.get("Requested Power Limit"),
        "power_default_limit": values.get("Default Power Limit"),
        "power_min_limit": values.get("Min Power Limit"),
        "power_max_limit": values.get("Max Power Limit"),
        "power_percent": max(0, min(100, percent)),
        "persistence_mode": persistence_mode,
    }


def set_gpu_persistence_mode(enabled):
    proc = run(["nvidia-smi", "-i", "0", "-pm", "1" if enabled else "0"], timeout=10)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "Persistence Mode konnte nicht gesetzt werden.").strip())


def validate_gpu_power_limit(power, limit):
    minimum = power.get("power_min_limit")
    maximum = power.get("power_max_limit")
    if minimum is not None and limit < minimum:
        raise RuntimeError(f"Power Limit zu niedrig. Minimum: {minimum:g} W")
    if maximum is not None and limit > maximum:
        raise RuntimeError(f"Power Limit zu hoch. Maximum: {maximum:g} W")


def set_gpu_power_limit(limit, persistence_mode=None, save_settings=True):
    power = gpu_power_status()
    if not power.get("power_available"):
        raise RuntimeError("NVIDIA Power-Werte sind nicht verfuegbar.")
    validate_gpu_power_limit(power, limit)
    if persistence_mode is not None:
        set_gpu_persistence_mode(bool(persistence_mode))
    proc = run(["nvidia-smi", "-i", "0", "-pl", str(int(round(limit)))], timeout=10)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "Power Limit konnte nicht gesetzt werden.").strip())
    if save_settings:
        save_nvidia_power_settings(limit, bool(persistence_mode) if persistence_mode is not None else power.get("persistence_mode", False))
    return gpu_power_status()


def apply_saved_nvidia_power_settings():
    settings = load_nvidia_power_settings()
    limit = settings.get("power_limit")
    if not settings.get("enabled") or limit is None:
        return
    try:
        power = gpu_power_status()
        if not power.get("power_available"):
            print("vLLM WebGUI NVIDIA Power: keine Power-Werte verfuegbar, ueberspringe Reapply.", flush=True)
            return
        validate_gpu_power_limit(power, limit)
        set_gpu_power_limit(limit, persistence_mode=settings.get("persistence_mode", False), save_settings=False)
        print(f"vLLM WebGUI NVIDIA Power: {limit:g} W re-applied, persistence={settings.get('persistence_mode', False)}", flush=True)
    except Exception as exc:
        print(f"vLLM WebGUI NVIDIA Power: gespeichertes Limit nicht angewendet: {exc}", flush=True)


def nvidia_power_reapply_loop():
    for _ in range(60):
        if nvidia_smi_ok():
            apply_saved_nvidia_power_settings()
            return
        time.sleep(2)
    print("vLLM WebGUI NVIDIA Power: nvidia-smi nach 120s nicht bereit, ueberspringe Reapply.", flush=True)


def start_nvidia_power_reconciler():
    thread = threading.Thread(target=nvidia_power_reapply_loop, daemon=True)
    thread.start()


def disk_status():
    proc = run(["df", "-B1", "--output=source,target,size,used,pcent", "-x", "tmpfs", "-x", "devtmpfs"], timeout=4)
    if proc.returncode != 0:
        return []
    disks = []
    seen = set()
    for line in proc.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 5:
            continue
        source, target, size, used, percent = parts[:5]
        if not source.startswith("/dev/"):
            continue
        key = (source, target)
        if key in seen:
            continue
        seen.add(key)
        try:
            size_int = int(size)
            used_int = int(used)
            percent_float = float(percent.rstrip("%"))
        except ValueError:
            continue
        if size_int <= 0:
            continue
        disks.append({
            "source": source,
            "mount": target,
            "used": used_int,
            "total": size_int,
            "percent": round(max(0, min(100, percent_float)), 1),
        })
    disks.sort(key=lambda item: (item["mount"] != "/", item["mount"]))
    return disks


def psu_status():
    with PSU_IO_LOCK:
        return _psu_status_unlocked()


def _psu_status_unlocked():
    if not shutil.which("liquidctl"):
        return None
    for chip in sorted(PSU_HWMON_ROOT.glob("hwmon*")):
        try:
            if (chip / "name").read_text(encoding="ascii").strip() != "corsairpsu":
                continue
        except OSError:
            continue

        def read_sensor(name, minimum, maximum):
            try:
                value = int((chip / name).read_text(encoding="ascii").strip())
                return value if minimum <= value <= maximum else None
            except (OSError, ValueError):
                return None

        case_temp = read_sensor("temp2_input", -40000, 150000)
        vrm_temp = read_sensor("temp1_input", -40000, 150000)
        fan_rpm = read_sensor("fan1_input", 0, 10000)
        pwm = read_sensor("pwm1", 0, 255)
        power_uw = read_sensor("power1_input", 0, 10000000000)
        rated_power_uw = read_sensor("power1_rated_max", 100000000, 10000000000)
        return {
            "available": True,
            "case_temp": round(case_temp / 1000, 1) if case_temp is not None else None,
            "vrm_temp": round(vrm_temp / 1000, 1) if vrm_temp is not None else None,
            "fan_rpm": fan_rpm,
            "pwm_percent": round(pwm / 255 * 100) if pwm is not None else None,
            "power_w": round(power_uw / 1000000, 1) if power_uw is not None else None,
            "rated_power_w": round(rated_power_uw / 1000000, 1) if rated_power_uw is not None else None,
        }
    return None


def system_metrics():
    gpu = gpu_status()
    cpu_temp_source = load_ui_settings()["view"]["cpuTempSource"]
    psu = psu_status()
    if psu:
        psu["rated_power_w"] = psu_power_history.effective_rating(psu.get("rated_power_w"))
    return {
        "cpu": {"percent": cpu_percent()},
        "ram": memory_status(),
        "cpu_temp": cpu_temperature_status(cpu_temp_source),
        "gpu": gpu,
        "disks": disk_status(),
        "psu": psu,
        "psu_control": psu_fan_controller.status(),
    }


def read_fan_temperature(sensor):
    cpu = None
    gpu = None
    if sensor in ("cpu", "max"):
        source = load_ui_settings()["view"]["cpuTempSource"]
        cpu = cpu_temperature_status(source)["temp"]
    if sensor in ("gpu", "max") and shutil.which("nvidia-smi"):
        proc = run(["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"], timeout=4)
        if proc.returncode == 0:
            try:
                gpu = float(proc.stdout.splitlines()[0].strip())
            except (IndexError, ValueError):
                pass
    if sensor == "cpu":
        return cpu
    if sensor == "gpu":
        return gpu
    return max(cpu, gpu) if cpu is not None and gpu is not None else None


fan_controller = FanController(FAN_CONTROL_FILE, read_fan_temperature)
psu_fan_controller = PsuFanController(PSU_FAN_CONFIG_FILE, PSU_FAN_MARKER_FILE, psu_status)
psu_power_history = PsuPowerHistory(PSU_POWER_HISTORY_FILE, psu_status)


def size_to_bytes(value, unit):
    factors = {
        "B": 1,
        "KB": 1000,
        "MB": 1000 ** 2,
        "GB": 1000 ** 3,
        "TB": 1000 ** 4,
        "KIB": 1024,
        "MIB": 1024 ** 2,
        "GIB": 1024 ** 3,
        "TIB": 1024 ** 4,
    }
    return float(value) * factors.get(unit.upper(), 1)


def extract_progress_percent(text):
    values = []
    for match in PERCENT_RE.finditer(text):
        try:
            values.append((match.start(), float(match.group(1))))
        except ValueError:
            pass
    for match in SIZE_RE.finditer(text):
        current = size_to_bytes(match.group(1), match.group(2))
        total = size_to_bytes(match.group(3), match.group(4))
        if total > 0:
            values.append((match.start(), min(100.0, max(0.0, current / total * 100.0))))
    if not values:
        return None
    values.sort(key=lambda item: item[0])
    return int(values[-1][1])


def progress_from_text(text, allow_complete=False):
    percent = extract_progress_percent(text)
    if percent is None:
        return None
    if percent >= 100 and not allow_complete:
        return None
    return max(0, min(99 if not allow_complete else 100, percent))


def latest_start_job_for(name):
    with jobs_lock:
        labels = {f"start {name}", f"autostart {name}"}
        matching = [
            job for job in jobs.values()
            if job.get("label") in labels and job.get("status") == "running"
        ]
        if not matching:
            return None
        return max(matching, key=lambda job: job.get("started", 0))


def download_progress_for(item, status, api_ready):
    name = item["name"]
    if api_ready:
        return {"percent": 100, "active": False, "label": "API bereit"}

    job = latest_start_job_for(name)
    if job:
        text = "\n".join(job.get("log", []))
        percent = progress_from_text(text)
        return {
            "percent": percent,
            "active": True,
            "label": "Download/Start laeuft" if percent is None else f"{percent}%",
        }

    if status == "running":
        logs = tail_logs(name, lines=220)
        if "Application startup complete" in logs:
            percent = 99
            active = True
            label = "Server startet, API pruefen"
        elif "Graph capturing finished" in logs:
            percent = 95
            active = True
            label = "Startet 95%"
        elif "Loading weights took" in logs or "Model loading took" in logs:
            percent = 80
            active = True
            label = "Laedt Modell 80%"
        elif "Loading model from scratch" in logs:
            percent = 50
            active = True
            label = "Laedt Modell 50%"
        else:
            percent = progress_from_text(logs)
            active = True
            label = "Download/Start laeuft" if percent is None else f"{percent}%"
        return {
            "percent": percent,
            "active": active,
            "label": label,
        }

    return {"percent": 0, "active": False, "label": "0%"}


def api_status_ready(item):
    try:
      port = int(item.get("port", 0))
    except Exception:
      return False
    if port <= 0:
      return False

    request = (
        f"GET /v1/models HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii")
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.6) as sock:
            sock.settimeout(0.8)
            sock.sendall(request)
            data = sock.recv(128)
    except OSError:
        return False
    return data.startswith(b"HTTP/1.1 200") or data.startswith(b"HTTP/1.0 200")


def diagnose_logs(logs):
    if "DeepseekV4 fp8_ds_mla layout only supports fp8 kv-cache" in logs:
        return "DeepSeek-V4 braucht fuer dieses FP8/MLA-Layout einen FP8-KV-Cache. In Extra Args z.B. --kv-cache-dtype fp8 setzen und Container neu starten."
    if "Downloaded GGUF files not found" in logs and "quant_type" in logs:
        return "GGUF-Plugin findet die geladene Quantisierung nicht, obwohl sie im HF-Cache liegen kann. Container erneut starten: die WebGUI nutzt dann vorhandene Dateien aus snapshots/<hash>/<quant>/ direkt als lokale GGUF-Dateien."
    if "Can't get gguf config for qwen3_vl" in logs:
        return "Qwen3-VL GGUF wird vom vLLM-GGUF-Plugin nicht unterstuetzt. Nutze dafuer das normale Hugging-Face/Safetensors-Modell oder eine andere Runtime."
    gguf_config_error = re.search(r"Can't get gguf config for ([A-Za-z0-9_.-]+)", logs)
    if gguf_config_error:
        return f"GGUF nicht von vLLM-Plugin unterstuetzt: config fuer {gguf_config_error.group(1)} fehlt."
    if "Failed to map GGUF parameters" in logs and "linear_attn" in logs:
        return "GGUF nicht von vLLM-Plugin unterstuetzt: linear_attn/GDN-Gewichte koennen nicht gemappt werden. Der fast-path-Hinweis ist nur eine Warnung."
    if "Unknown gguf model_type: qwen3_5" in logs:
        return "GGUF-Plugin kennt qwen3_5 nicht. Container neu erstellen, damit der WebGUI-Patch greift."
    unknown_type = re.search(r"Unknown gguf model_type: ([A-Za-z0-9_.-]+)", logs)
    if unknown_type:
        return f"GGUF nicht von vLLM-Plugin unterstuetzt: model_type {unknown_type.group(1)} ist unbekannt."
    if "Qwen3_5VisionConfig" in logs or "Qwen3_5Config" in logs:
        return "Qwen3.5/3.6 GGUF braucht Plugin-Kompatibilitaets-Patch. Container neu erstellen."
    if "CUDA out of memory" in logs or "out of memory" in logs.lower():
        return "Nicht genug VRAM/RAM. Max Model Len senken oder kleineres/staerker quantisiertes Modell nutzen."
    return ""


def latest_throughput_for(name, status):
    if status != "running":
        return {}
    logs = tail_logs(name, lines=120)
    for line in reversed(logs.splitlines()):
        match = THROUGHPUT_RE.search(line)
        if not match:
            continue
        prompt, generation = match.groups()
        kv_match = KV_CACHE_RE.search(line)
        hit_match = PREFIX_HIT_RE.search(line)
        kv_cache = kv_match.group(1) if kv_match else None
        hit_rate = hit_match.group(1) if hit_match else None
        parts = [f"Avg pro {prompt}", f"Avg gen {generation}"]
        title = [f"Avg prompt throughput: {prompt} tokens/s", f"Avg generation throughput: {generation} tokens/s"]
        if kv_cache is not None:
            parts.append(f"KV cache: {kv_cache}%")
            title.append(f"GPU KV cache usage: {kv_cache}%")
        if hit_rate is not None:
            parts.append(f"hit rate: {hit_rate}%")
            title.append(f"Prefix cache hit rate: {hit_rate}%")
        return {
            "prompt": prompt,
            "generation": generation,
            "kv_cache": kv_cache,
            "hit_rate": hit_rate,
            "label": " | ".join(parts),
            "title": " | ".join(title),
        }
    return {}


def docker_status_for(item):
    name = item["name"]
    status = "missing"
    if container_exists(name):
        status = "running" if container_running(name) else "stopped"
    labels = container_labels(name) if status != "missing" else {}
    api_ready = api_status_ready(item) if status == "running" else False
    api_url = api_base_url(item)
    progress = download_progress_for(item, status, api_ready)
    diagnostic = diagnose_logs(tail_logs(name, lines=260)) if status != "missing" and not api_ready else ""
    startup_status = startup_status_for(name, status, api_ready)
    runtime_status = runtime_status_for(name, api_ready)
    throughput_status = latest_throughput_for(name, status)
    model_size = model_size_for(item)
    return {
        "status": status,
        "api_status": "ready" if api_ready else "not_ready",
        "api_ready": api_ready,
        "api_url": api_url if api_ready else "",
        "api_models_url": api_models_url(item) if api_ready else "",
        "diagnostic": diagnostic,
        "startup_status": startup_status,
        "runtime_status": runtime_status,
        "throughput_status": throughput_status,
        "runtime_total_seconds": runtime_status["total_seconds"],
        "runtime_total_text": runtime_status["text"],
        "download_progress": progress,
        "model_size_bytes": model_size,
        "model_size_label": human_size(model_size) if model_size else "",
        "config_current": status != "missing" and container_runtime_current(name, item),
        "url": api_url,
    }


def external_docker_status_for(name):
    status = "running" if container_running(name) else "stopped"
    ports = docker_container_ports(name)
    image = docker_container_image(name)
    restart_policy = docker_container_restart_policy(name)
    return {
        "name": name,
        "external": True,
        "status": status,
        "api_status": "external",
        "api_ready": False,
        "api_url": "",
        "api_models_url": "",
        "diagnostic": "",
        "startup_status": {"text": "", "title": "", "sort_seconds": None},
        "runtime_status": {"text": "Externer Container", "total_seconds": 0, "active": False},
        "throughput_status": {},
        "runtime_total_seconds": 0,
        "runtime_total_text": "Externer Container",
        "download_progress": {"percent": None, "active": False, "label": "-"},
        "model_size_bytes": 0,
        "model_size_label": "",
        "config_current": True,
        "profile": "extern",
        "model_format": "external",
        "model": image or "Docker Container",
        "image": image,
        "port": ports["first_port"],
        "port_label": ports["label"],
        "autostart": restart_policy not in ("", "no"),
        "autostart_label": restart_policy or "no",
        "notify": False,
        "notifications_available": False,
        "url": "",
    }


def tail_logs(name, lines=160):
    if not docker_available():
        return ""
    if not container_exists(name):
        return ""
    proc = run(["docker", "logs", name, "--tail", str(lines)])
    return (proc.stdout or "") + (proc.stderr or "")


def container_status():
    cfg_items = list_configured()
    ui_settings = load_ui_settings()
    notify_available = notifications_available(ui_settings)
    containers = []
    configured_names = {item.get("name") for item in cfg_items}
    for item in cfg_items:
        merged = dict(item)
        merged.pop("hf_token", None)
        merged["hf_token_set"] = bool(item.get("hf_token"))
        merged["notify"] = bool(item.get("notify"))
        merged["notifications_available"] = notify_available
        merged["external"] = False
        merged.update(docker_status_for(item))
        containers.append(merged)
    for name in docker_container_names():
        if name in configured_names:
            continue
        containers.append(external_docker_status_for(name))
    containers.sort(key=lambda c: (int(c.get("port", 0)), c.get("name", "")))
    return {
        "containers": containers,
        "ports_in_use": sorted(host_ports_in_use()),
    }


def overview_status():
    return {
        "runner_version": RUNNER_VERSION,
        "docker": docker_available(),
        "nvidia_smi": nvidia_smi_ok(),
        "nvidia_container_toolkit": nvidia_container_toolkit_ok(),
        "docker_nvidia_runtime": docker_nvidia_runtime_ok(),
        "ip": local_ip(),
        "web_port": PORT,
    }


def jobs_status():
    with jobs_lock:
        job_values = list(jobs.values())[-20:]
    return {"jobs": job_values}


def system_status():
    containers = container_status()
    overview = overview_status()
    jobs_data = jobs_status()
    return {
        **overview,
        "ports_in_use": containers["ports_in_use"],
        "system": system_metrics(),
        "containers": containers["containers"],
        "jobs": jobs_data["jobs"],
    }


def autostart_configured_containers():
    for attempt in range(60):
        if docker_daemon_ready():
            break
        time.sleep(2)
    else:
        print("vLLM WebGUI autostart: Docker daemon not ready after 120s", flush=True)
        return

    for item in list_configured():
        if not item.get("autostart"):
            continue
        name = item["name"]
        try:
            if container_exists(name):
                run(["docker", "update", "--restart", "unless-stopped", name])
            if not container_exists(name) or not container_running(name):
                start_background(f"autostart {name}", job_start_container, name)
            elif not api_status_ready(item):
                ensure_start_attempt(name, "restart")
        except Exception as exc:
            print(f"vLLM WebGUI autostart failed for {name}: {exc}", flush=True)


def start_autostart_reconciler():
    thread = threading.Thread(target=autostart_configured_containers, daemon=True)
    thread.start()


def maybe_notify_container_issue(item, status, api_ready):
    name = item.get("name")
    if not name:
        return
    with notification_lock:
        state = notification_state.setdefault(name, {"was_running": False, "last_key": ""})

    if not item.get("notify"):
        with notification_lock:
            state["was_running"] = status == "running"
            state["last_key"] = ""
        return

    settings = load_ui_settings()
    if not notifications_available(settings):
        with notification_lock:
            state["was_running"] = status == "running"
            state["last_key"] = ""
        return

    if status == "running":
        diagnostic = "" if api_ready else diagnose_logs(tail_logs(name, lines=260))
        key = f"diagnostic:{diagnostic}" if diagnostic else ""
        should_send = bool(diagnostic)
        with notification_lock:
            previous_key = state.get("last_key", "")
            state["was_running"] = True
            if not diagnostic:
                state["last_key"] = ""
        if should_send and key != previous_key:
            title = f"vLLM Fehler: {name}"
            send_configured_notifications(title, notification_message(name, diagnostic, item), settings)
            with notification_lock:
                state["last_key"] = key
        return

    with notification_lock:
        was_running = bool(state.get("was_running"))
        previous_key = state.get("last_key", "")
        state["was_running"] = False
    if not was_running or expected_stop(name):
        return

    reason = f"Container unerwartet beendet: {container_exit_summary(name)}"
    key = f"crash:{reason}"
    if key == previous_key:
        return
    title = f"vLLM Crash/Kill: {name}"
    send_configured_notifications(title, notification_message(name, reason, item), settings)
    with notification_lock:
        state["last_key"] = key


def maybe_notify_system_metrics(metrics, settings):
    notifications = settings.get("notifications", {})
    gpu = metrics.get("gpu", {})
    ram = metrics.get("ram", {})
    disks = displayed_disks(metrics, settings)
    for kind in ("ntfy", "email", "telegram"):
        cfg = notifications.get(kind, {})
        if not notification_configured(kind, settings):
            continue
        monitors = cfg.get("monitors", {})
        checks = [
            ("temp", "temp", "Temp", gpu.get("temp"), "C"),
            ("vram", "vram", "VRAM", gpu.get("vram_percent"), "%"),
            ("ram", "ram", "RAM", ram.get("percent"), "%"),
        ]
        for monitor_type, metric_key, label, value, unit in checks:
            monitor = monitors.get(monitor_type, {}) if isinstance(monitors.get(monitor_type), dict) else {}
            if not monitor.get("enabled", False):
                alert_transition_key(f"{kind}:{metric_key}:", False)
                continue
            try:
                notify_metric_if_needed(kind, cfg, metric_key, monitor_type, label, value, monitor.get("limit", 0), unit)
            except Exception as exc:
                print(f"vLLM WebGUI notification failed for {kind}/{metric_key}: {exc}", flush=True)
        disk_monitors = monitors.get("disks", {}) if isinstance(monitors.get("disks"), dict) else {}
        for index, disk in enumerate(disks, start=1):
            key = disk_key(disk)
            monitor = disk_monitors.get(key, {}) if isinstance(disk_monitors.get(key), dict) else {}
            label = f"HDD{index}"
            state_key = f"{kind}:disk:{key}"
            if not monitor.get("enabled", False):
                alert_transition_key(state_key, False)
                continue
            try:
                notify_metric_if_needed(kind, cfg, "disk", "disk", label, disk.get("percent"), monitor.get("limit", 0), "%", key)
            except Exception as exc:
                print(f"vLLM WebGUI notification failed for {kind}/disk {key}: {exc}", flush=True)


def runtime_monitor_loop():
    interval = max(2, int(os.environ.get("VLLM_WEBGUI_RUNTIME_MONITOR_INTERVAL", "5") or 5))
    while True:
        try:
            if docker_daemon_ready():
                settings = load_ui_settings()
                metrics = system_metrics()
                maybe_notify_system_metrics(metrics, settings)
                for item in list_configured():
                    name = item.get("name")
                    if not name:
                        continue
                    if container_running(name):
                        api_ready = api_status_ready(item)
                        startup_status_for(name, "running", api_ready)
                        runtime_status_for(name, api_ready)
                        maybe_notify_container_issue(item, "running", api_ready)
                    else:
                        status = "stopped" if container_exists(name) else "missing"
                        startup_status_for(name, status, False)
                        runtime_status_for(name, False)
                        maybe_notify_container_issue(item, status, False)
        except Exception as exc:
            print(f"vLLM WebGUI runtime monitor failed: {exc}", flush=True)
        time.sleep(interval)


def start_runtime_monitor():
    thread = threading.Thread(target=runtime_monitor_loop, daemon=True)
    thread.start()


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC_DIR), **kwargs)

    def send_json(self, data, code=200):
        payload = json.dumps(data, indent=2).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/status":
            self.send_json(system_status())
            return
        if parsed.path == "/api/overview":
            self.send_json(overview_status())
            return
        if parsed.path == "/api/system":
            self.send_json({"system": system_metrics()})
            return
        if parsed.path == "/api/containers":
            self.send_json(container_status())
            return
        if parsed.path == "/api/ui-settings":
            self.send_json({"settings": load_ui_settings()})
            return
        if parsed.path == "/api/fans":
            self.send_json(fan_controller.status())
            return
        if parsed.path == "/api/psu-fan":
            self.send_json(psu_fan_controller.status())
            return
        if parsed.path == "/api/psu-power-history":
            psu = psu_status()
            self.send_json(psu_power_history.status(psu.get("rated_power_w") if psu else None))
            return
        if parsed.path == "/api/jobs":
            self.send_json(jobs_status())
            return
        if parsed.path.startswith("/api/containers/") and parsed.path.endswith("/logs"):
            name = parsed.path.split("/")[3]
            self.send_json({"name": name, "logs": tail_logs(name)})
            return
        if parsed.path.startswith("/api/jobs/"):
            job_id = parsed.path.rsplit("/", 1)[-1]
            with jobs_lock:
                job = jobs.get(job_id)
            self.send_json(job or {"error": "job not found"}, 200 if job else 404)
            return
        return super().do_GET()

    def do_POST(self):
        try:
            parsed = urlparse(self.path)
            if parsed.path == "/api/containers":
                data = self.read_json()
                old_name = data.get("old_name") or data.get("name")
                old_item = find_config(old_name) if old_name else None
                item = validate_container(data, old_name=old_name, old_item=old_item)
                if "notify" not in data and old_item:
                    item["notify"] = bool(old_item.get("notify"))
                rename_cache_dir(old_name, item["name"])
                rename_startup_stats(old_name, item["name"])
                removed_cache = cleanup_stale_hf_cache(item)
                upsert_config(item)
                sync_container_restart_policy(item)
                self.send_json({
                    "ok": True,
                    "container": {k: v for k, v in item.items() if k != "hf_token"},
                    "removed_cache": removed_cache,
                })
                return
            if parsed.path == "/api/nvidia/repair":
                job_id = start_background("repair nvidia docker", job_repair_nvidia)
                self.send_json({"ok": True, "job_id": job_id})
                return
            if parsed.path == "/api/nvidia/power-limit":
                data = self.read_json()
                try:
                    limit = float(data.get("limit"))
                except (TypeError, ValueError):
                    raise RuntimeError("Power Limit muss eine Zahl in Watt sein.")
                persistence_mode = data.get("persistence_mode")
                power = set_gpu_power_limit(limit, persistence_mode=bool(persistence_mode) if persistence_mode is not None else None)
                self.send_json({"ok": True, "power": power})
                return
            if parsed.path == "/api/notifications/test":
                data = self.read_json()
                kind = str(data.get("type", "")).strip()
                notifications = normalize_notifications(data.get("notifications", {}))
                cfg = notifications.get(kind, {})
                if kind not in ("ntfy", "email", "telegram"):
                    raise RuntimeError("Unbekannter Benachrichtigungs-Typ")
                if not notification_configured(kind, {"notifications": {kind: cfg}}):
                    raise RuntimeError("Benachrichtigung ist nicht vollstaendig eingerichtet")
                send_notification(kind, cfg, "vLLM WebGUI Test", "Test-Benachrichtigung aus der vLLM WebGUI.")
                self.send_json({"ok": True})
                return
            if parsed.path == "/api/ui-settings":
                settings = save_ui_settings(self.read_json())
                self.send_json({"ok": True, "settings": settings})
                return
            if parsed.path == "/api/fans":
                self.send_json({"ok": True, **fan_controller.save(self.read_json())})
                return
            if parsed.path == "/api/psu-fan":
                self.send_json({"ok": True, **psu_fan_controller.save(self.read_json())})
                return
            if parsed.path == "/api/psu-power-history":
                rating = psu_power_history.set_rating(self.read_json().get("rated_power_w"))
                self.send_json({"ok": True, "rated_power_w": rating})
                return
            if parsed.path.startswith("/api/containers/"):
                parts = parsed.path.strip("/").split("/")
                name = parts[2]
                action = parts[3] if len(parts) > 3 else ""
                if action == "runtime":
                    data = self.read_json()
                    seconds = int(data.get("seconds", 0) or 0)
                    self.send_json({"ok": True, "runtime_status": set_runtime_seconds(name, seconds)})
                    return
                if action == "notify":
                    data = self.read_json()
                    enabled = bool(data.get("enabled", False))
                    if enabled and not notifications_available():
                        raise RuntimeError("Erst Benachrichtigungen in den Einstellungen einrichten")
                    notify_state = set_container_notify(name, enabled)
                    item = find_config(name)
                    event = "Container Benachrichtigung aktiviert" if notify_state else "Container Benachrichtigung deaktiviert"
                    notify_container_event(name, "notify_toggle", event, item, require_container_notify=False)
                    self.send_json({"ok": True, "notify": notify_state})
                    return
                if action == "start":
                    job_id = start_background(f"start {name}", job_start_container, name)
                    self.send_json({"ok": True, "job_id": job_id})
                    return
                if action == "stop":
                    job_id = start_background(f"stop {name}", job_stop_container, name)
                    self.send_json({"ok": True, "job_id": job_id})
                    return
                if action == "unload":
                    job_id = start_background(f"unload {name}", job_unload_container, name)
                    self.send_json({"ok": True, "job_id": job_id})
                    return
                if action == "clear-cache":
                    job_id = start_background(f"clear cache {name}", job_clear_model_cache, name)
                    self.send_json({"ok": True, "job_id": job_id})
                    return
            self.send_json({"error": "not found"}, 404)
        except Exception as exc:
            self.send_json({"error": str(exc)}, 400)

    def do_DELETE(self):
        try:
            parsed = urlparse(self.path)
            if parsed.path.startswith("/api/containers/"):
                name = parsed.path.rsplit("/", 1)[-1]
                remove_cache = parse_qs(parsed.query).get("remove_cache", ["0"])[0] == "1"
                job_id = start_background(f"remove {name}", job_remove_container, name, remove_cache)
                self.send_json({"ok": True, "job_id": job_id})
                return
            self.send_json({"error": "not found"}, 404)
        except Exception as exc:
            self.send_json({"error": str(exc)}, 400)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--reset-fans":
        try:
            fan_controller.restore()
        finally:
            psu_fan_controller.restore()
        return
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    HF_CACHE_BASE.mkdir(parents=True, exist_ok=True)
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    start_autostart_reconciler()
    start_runtime_monitor()
    start_nvidia_power_reconciler()
    fan_controller.start()
    psu_fan_controller.start()
    psu_power_history.start()
    print(f"vLLM WebGUI listening on http://{HOST}:{PORT}/", flush=True)
    try:
        server.serve_forever()
    finally:
        try:
            psu_power_history.stop()
        finally:
            try:
                psu_fan_controller.stop()
            finally:
                fan_controller.stop()


if __name__ == "__main__":
    main()
