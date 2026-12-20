import json
import os
import threading
from pathlib import Path
from urllib.parse import urlsplit


TOOL_GROUPS = {
    "Vision": (
        "analyze_image", "compare_images", "analyze_ui", "extract_text",
        "identify_components", "ask_vision", "suggest_css", "compare_ui", "check_accessibility",
    ),
    "Code": ("review_code", "analyze_error"),
    "System": ("get_model_info", "test_connection"),
}
TOOL_NAMES = tuple(name for group in TOOL_GROUPS.values() for name in group)
DEFAULT_URL = os.getenv("VLLM_BASE_URL", "http://host.docker.internal:18011/v1")


def normalize_base_url(value):
    text = str(value or "").strip().rstrip("/")
    parsed = urlsplit(text)
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Ungueltiger vLLM-Port") from exc
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or port == 0 or not parsed.path.endswith("/v1")):
        raise ValueError("API Base URL muss http(s)://host:port/v1 sein")
    return text


def clean_config(data):
    if not isinstance(data, dict):
        raise ValueError("Ungueltige Konfiguration")
    url = normalize_base_url(data.get("base_url") or DEFAULT_URL)
    model = str(data.get("model", "")).strip()
    if len(model) > 256 or any(char.isspace() for char in model):
        raise ValueError("Ungueltiger Modellname")
    enabled = data.get("enabled_tools", {})
    if not isinstance(enabled, dict) or set(enabled) - set(TOOL_NAMES):
        raise ValueError("Unbekannte Werkzeuge")
    if any(type(value) is not bool for value in enabled.values()):
        raise ValueError("Werkzeugstatus muss Ja/Nein sein")
    return {
        "base_url": url,
        "model": model,
        "enabled_tools": {name: enabled.get(name, True) for name in TOOL_NAMES},
    }


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


class Store:
    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self.config_path = self.data_dir / "config.json"
        self.stats_path = self.data_dir / "stats.json"
        self.lock = threading.RLock()
        self.config = self._load_config()
        self.stats = self._load_stats()

    def _load_config(self):
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {}
        return clean_config(data)

    def _load_stats(self):
        try:
            data = json.loads(self.stats_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("stats")
            return {key: max(0, int(data.get(key, 0))) for key in ("calls", "tokens", "errors")}
        except (FileNotFoundError, ValueError, TypeError):
            return {"calls": 0, "tokens": 0, "errors": 0}

    def get_config(self):
        with self.lock:
            return {**self.config, "enabled_tools": dict(self.config["enabled_tools"])}

    def save_config(self, value):
        clean = clean_config(value)
        with self.lock:
            atomic_json(self.config_path, clean)
            self.config = clean
            return self.get_config()

    def get_stats(self):
        with self.lock:
            return dict(self.stats)

    def reset_stats(self):
        with self.lock:
            cleared = {"calls": 0, "tokens": 0, "errors": 0}
            atomic_json(self.stats_path, cleared)
            self.stats = cleared
            return dict(cleared)

    def record_call(self, tokens=0, failed=False):
        with self.lock:
            next_stats = dict(self.stats)
            next_stats["calls"] += 1
            next_stats["tokens"] += max(0, int(tokens or 0))
            next_stats["errors"] += int(bool(failed))
            atomic_json(self.stats_path, next_stats)
            self.stats = next_stats

