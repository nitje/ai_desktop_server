import json
import math
import os
import threading
import time
from pathlib import Path


HISTORY_SECONDS = 24 * 60 * 60
SAMPLE_SECONDS = 60
MAX_SAMPLES = HISTORY_SECONDS // SAMPLE_SECONDS + 2
DEFAULT_RATED_POWER_W = 1500


class PsuPowerHistory:
    def __init__(self, path, reader):
        self.path = Path(path)
        self.reader = reader
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = None
        self.rated_power_w = None
        self.samples = []
        self._load()

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            rating = data.get("rated_power_w")
            if rating is not None and 100 <= int(rating) <= 5000:
                self.rated_power_w = int(rating)
            now = time.time()
            self.samples = [
                {"ts": float(item["ts"]), "watts": float(item["watts"])}
                for item in data.get("samples", [])
                if isinstance(item, dict)
                and isinstance(item.get("ts"), (int, float))
                and isinstance(item.get("watts"), (int, float))
                and math.isfinite(item["ts"])
                and math.isfinite(item["watts"])
                and now - HISTORY_SECONDS <= item["ts"] <= now + SAMPLE_SECONDS
                and 0 <= item["watts"] <= 10000
            ][-MAX_SAMPLES:]
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            self.samples = []

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(self.path.name + ".tmp")
        temp.write_text(json.dumps({
            "rated_power_w": self.rated_power_w,
            "samples": self.samples,
        }, separators=(",", ":")), encoding="utf-8")
        os.replace(temp, self.path)

    def effective_rating(self, hardware_rating=None):
        with self.lock:
            return self.rated_power_w or hardware_rating or DEFAULT_RATED_POWER_W

    def status(self, hardware_rating=None):
        with self.lock:
            cutoff = time.time() - HISTORY_SECONDS
            return {
                "rated_power_w": self.rated_power_w or hardware_rating or DEFAULT_RATED_POWER_W,
                "samples": [sample.copy() for sample in self.samples if sample["ts"] >= cutoff],
            }

    def set_rating(self, value):
        if isinstance(value, bool):
            raise ValueError("Nennleistung muss zwischen 100 und 5000 W liegen")
        try:
            rating = int(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Nennleistung muss zwischen 100 und 5000 W liegen") from exc
        if str(value).strip() != str(rating) or not 100 <= rating <= 5000:
            raise ValueError("Nennleistung muss zwischen 100 und 5000 W liegen")
        with self.lock:
            self.rated_power_w = rating
            self._save()
        return rating

    def record(self, watts, timestamp=None):
        if watts is None or not isinstance(watts, (int, float)) or not math.isfinite(watts) or not 0 <= watts <= 10000:
            return False
        timestamp = time.time() if timestamp is None else timestamp
        with self.lock:
            cutoff = timestamp - HISTORY_SECONDS
            self.samples = [sample for sample in self.samples if sample["ts"] >= cutoff]
            self.samples.append({"ts": float(timestamp), "watts": round(float(watts), 1)})
            self.samples = self.samples[-MAX_SAMPLES:]
            self._save()
        return True

    def _loop(self):
        while not self.stop_event.is_set():
            try:
                status = self.reader()
                if status:
                    self.record(status.get("power_w"))
            except Exception as exc:
                print(f"PSU-Power-Verlauf: {exc}", flush=True)
            self.stop_event.wait(SAMPLE_SECONDS)

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._loop, daemon=True, name="psu-power-history")
            self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=5)
