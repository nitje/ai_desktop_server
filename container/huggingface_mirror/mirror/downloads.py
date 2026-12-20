import errno
import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit

import requests
from cryptography.fernet import InvalidToken

from .settings import read_secret
from .validation import COMMIT, file_path


LOG = logging.getLogger(__name__)
UPSTREAM = "https://huggingface.co"
CHUNK_SIZE = 1024 * 1024


class DownloadError(Exception):
    pass


class DownloadStopped(Exception):
    pass


class RateLimited(DownloadError):
    def __init__(self, headers):
        wait = 0
        retry = headers.get("Retry-After", "")
        try:
            wait = int(retry) if retry.isdigit() else int(parsedate_to_datetime(retry).timestamp() - time.time())
        except (ValueError, OverflowError):
            pass
        limit = re.search(r"(?:^|;)\s*t=(\d+)", headers.get("RateLimit", ""))
        seconds = max(wait, int(limit[1]) if limit else 0)
        self.until = int(time.time()) + (seconds + 1 if seconds > 0 else 300)
        super().__init__("Hugging Face hat das Anfragelimit erreicht. Die Warteschlange setzt später automatisch fort.")


def model_directory(root, model):
    return root / (model["repo"].replace("/", "--") + "--" + str(model["id"]))


def get_http(session, path, token, *, stream=False, offset=0):
    url = f"{UPSTREAM}{path}"
    for _ in range(10):
        parsed = urlsplit(url)
        hostname = parsed.hostname or ""
        if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443) or not (
            hostname == "huggingface.co" or hostname.endswith((".huggingface.co", ".hf.co"))
        ):
            raise DownloadError("Hugging Face hat auf eine unerwartete Downloadadresse verwiesen.")
        headers = {"Accept-Encoding": "identity", "User-Agent": "huggingface_mirror"}
        if token and hostname == "huggingface.co":
            headers["Authorization"] = f"Bearer {token}"
        if offset:
            headers["Range"] = f"bytes={offset}-"
        response = session.get(url, headers=headers, allow_redirects=False, stream=stream, timeout=(15, 60))
        if response.is_redirect:
            url = urljoin(url, response.headers["Location"])
            response.close()
            continue
        if response.status_code in (200, 206):
            return response
        response.close()
        if response.status_code == 429:
            raise RateLimited(response.headers)
        messages = {
            401: "Repository nicht erreichbar. Hugging-Face-Token und Modell-ID prüfen.",
            403: "Hugging Face verweigert den Zugriff. Token und Modellfreigabe prüfen.",
            404: "Modell, Revision oder Datei bei Hugging Face nicht gefunden. Bei privaten Modellen den Token prüfen.",
        }
        raise DownloadError(messages.get(response.status_code, f"Hugging Face antwortete mit HTTP {response.status_code}."))
    raise DownloadError("Hugging Face hat zu oft umgeleitet.")


def model_info(session, model, token):
    revision = quote(model["revision"], safe="")
    with get_http(session, f"/api/models/{model['repo']}/revision/{revision}?blobs=true", token) as response:
        info = response.json()
    sha = info.get("sha", "")
    if not isinstance(sha, str) or not COMMIT.fullmatch(sha) or not isinstance(info.get("siblings"), list):
        raise DownloadError("Hugging Face hat unvollständige Modellmetadaten geliefert.")
    files = {}
    for entry in info["siblings"]:
        name = file_path(entry["rfilename"])
        size = entry.get("size")
        blob = entry.get("blobId")
        lfs = entry.get("lfs")
        checksum = (lfs.get("sha256") or lfs.get("oid")) if lfs else blob
        length = 64 if lfs else 40
        if type(size) is not int or size < 0 or not isinstance(checksum, str) or not re.fullmatch(f"[a-f0-9]{{{length}}}", checksum):
            raise DownloadError("Hugging Face hat Dateimetadaten ohne gültige Größe oder Prüfsumme geliefert.")
        files[name] = {"size": size, "oid": blob or checksum, "etag": checksum, "lfs": bool(lfs)}
        if lfs:
            files[name]["pointer_size"] = lfs.get("pointerSize", 0)
    if not files:
        raise DownloadError("Dieses Repository enthält keine Dateien.")
    public = {key: info[key] for key in ("gated", "private", "pipeline_tag", "library_name", "tags", "config") if key in info}
    public.update(id=model["repo"], sha=sha, private=info.get("private", True))
    return public, files


class Worker:
    def __init__(self, store):
        self.store = store
        self.settings = store.settings
        self.shutdown = threading.Event()
        self.wake = threading.Event()
        self.thread = threading.Thread(target=self.run, name="mirror-worker", daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.shutdown.set()
        self.wake.set()
        self.thread.join(timeout=3)

    def claim(self):
        now = int(time.time())
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            model = db.execute(
                "SELECT * FROM models WHERE status = 'deleting' AND due_at <= ? ORDER BY id LIMIT 1", (now,)
            ).fetchone()
            if model:
                return model
            pause = db.execute("SELECT value FROM preferences WHERE key = 'rate_limit_until'").fetchone()
            if pause and pause["value"] > now:
                return None
            model = db.execute(
                """SELECT * FROM models WHERE due_at <= ? AND (status = 'queued'
                   OR (auto_update = 1 AND status IN ('ready', 'failed')))
                   ORDER BY status != 'queued', due_at, id LIMIT 1""",
                (now,),
            ).fetchone()
            if model:
                db.execute(
                    "UPDATE models SET status = 'running', error = NULL, progress_files = 0, total_files = 0 WHERE id = ?",
                    (model["id"],),
                )
            return model

    def run(self):
        with requests.Session() as session:
            session.trust_env = False
            while not self.shutdown.is_set():
                self.wake.clear()
                try:
                    model = self.claim()
                    if model:
                        self.run_job(session, model)
                        continue
                except Exception as error:
                    LOG.error("Warteschlange vorübergehend nicht verfügbar (%s).", type(error).__name__)
                self.wake.wait(timeout=5)

    def run_job(self, session, model):
        if model["status"] == "deleting":
            self.remove(model)
            return
        try:
            self.sync(session, model)
        except DownloadStopped:
            with self.store.db() as db:
                db.execute("UPDATE models SET status = 'queued' WHERE id = ? AND status = 'running'", (model["id"],))
        except RateLimited as error:
            with self.store.db() as db:
                db.execute(
                    """INSERT INTO preferences(key, value) VALUES ('rate_limit_until', ?)
                       ON CONFLICT(key) DO UPDATE SET value = max(value, excluded.value)""",
                    (error.until,),
                )
                db.execute(
                    "UPDATE models SET status = 'queued', error = ?, due_at = ? WHERE id = ? AND status = 'running'",
                    (str(error), error.until, model["id"]),
                )
        except DownloadError as error:
            self.fail(model, str(error))
        except (requests.RequestException, OSError, InvalidToken, ValueError, KeyError, TypeError) as error:
            if isinstance(error, OSError) and error.errno == errno.ENOSPC:
                message = "Auf dem Modelllaufwerk ist kein Speicherplatz mehr frei."
            elif isinstance(error, requests.RequestException):
                message = "Die Verbindung zu Hugging Face ist fehlgeschlagen. Der Download kann fortgesetzt werden."
            elif isinstance(error, InvalidToken):
                message = "Der Hugging-Face-Token konnte mit dem gespeicherten Schlüssel nicht entschlüsselt werden."
            else:
                message = "Datei, Metadaten oder Speicher sind fehlerhaft. Bitte Modell und NAS-Speicher prüfen."
            LOG.warning("Modell-Auftrag %s fehlgeschlagen (%s).", model["id"], type(error).__name__)
            self.fail(model, message)
        except Exception as error:
            LOG.error("Modell-Auftrag %s fehlgeschlagen (%s).", model["id"], type(error).__name__)
            self.fail(model, "Interner Downloadfehler. Der Auftrag kann erneut gestartet werden.")

    def fail(self, model, message):
        now = int(time.time())
        with self.store.db() as db:
            db.execute(
                """UPDATE models SET status = 'failed', error = ?, checked_at = ?, due_at = ?
                   WHERE id = ? AND status = 'running'""",
                (message, now, now + self.settings.update_interval, model["id"]),
            )

    def remove(self, model):
        directory = model_directory(self.settings.models, model)
        try:
            if directory.exists():
                shutil.rmtree(directory)
        except OSError:
            with self.store.db() as db:
                db.execute(
                    "UPDATE models SET error = ?, due_at = ? WHERE id = ?",
                    ("Dateien konnten noch nicht gelöscht werden. Der Mirror versucht es erneut.", int(time.time()) + 60, model["id"]),
                )
            return
        with self.store.db() as db:
            db.execute("DELETE FROM models WHERE id = ?", (model["id"],))

    def check_running(self, model_id):
        if self.shutdown.is_set():
            raise DownloadStopped
        with self.store.db() as db:
            status = db.execute("SELECT status FROM models WHERE id = ?", (model_id,)).fetchone()
        if not status or status["status"] != "running":
            raise DownloadStopped

    def token_for(self, model):
        if model["use_secret"]:
            value = read_secret(self.settings.hf_token_file)
            if not value:
                raise DownloadError("HF_TOKEN_FILE ist leer oder fehlt.")
            return value
        if model["token_id"]:
            with self.store.db() as db:
                row = db.execute("SELECT encrypted FROM upstream_tokens WHERE id = ?", (model["token_id"],)).fetchone()
            if not row:
                raise DownloadError("Der ausgewählte Hugging-Face-Token fehlt.")
            return self.store.cipher.decrypt(row["encrypted"]).decode()
        return None

    def sync(self, session, model):
        root = model_directory(self.settings.models, model)
        root.mkdir(exist_ok=True)
        if root.resolve().parent != self.settings.models:
            raise DownloadError("Das Modellverzeichnis liegt außerhalb des Modelllaufwerks.")
        token = self.token_for(model)
        info, files = model_info(session, model, token)
        commit = info["sha"]
        final = root / commit
        stage = root / f".staging-{commit}"
        with self.store.db() as db:
            db.execute(
                "UPDATE models SET total_files = ?, restricted = ? WHERE id = ? AND status = 'running'",
                (len(files), bool(info["private"] or info.get("gated")), model["id"]),
            )
            previous = db.execute(
                "SELECT files FROM snapshots WHERE model_id = ? AND sha = ?", (model["id"], model["current_sha"])
            ).fetchone()
        for stale in root.glob(".staging-*"):
            if stale != stage:
                shutil.rmtree(stale)
        if final.exists() and not all(valid_local_file(final, path, entry["size"]) for path, entry in files.items()):
            raise DownloadError("Eine veröffentlichte Kopie ist unvollständig. Dateien und Datenträger prüfen.")
        if not final.exists():
            content = stage / "files"
            parts = stage / "parts"
            content.mkdir(parents=True, exist_ok=True)
            parts.mkdir(exist_ok=True)
            old_files = json.loads(previous["files"]) if previous else {}
            for count, (name, entry) in enumerate(files.items(), 1):
                self.check_running(model["id"])
                target = content / name
                old = old_files.get(name)
                if not valid_local_file(content, name, entry["size"]):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if old and old["etag"] == entry["etag"] and valid_local_file(root / model["current_sha"], name, entry["size"]):
                        try:
                            os.link(root / model["current_sha"] / name, target)
                        except OSError:
                            pass
                    if not valid_local_file(content, name, entry["size"]):
                        part = parts / hashlib.sha256(name.encode()).hexdigest()
                        self.fetch_file(session, token, model, commit, name, entry, part)
                        part.replace(target)
                if count % 10 == 0 or count == len(files):
                    with self.store.db() as db:
                        db.execute("UPDATE models SET progress_files = ? WHERE id = ?", (count, model["id"]))
            self.check_running(model["id"])
            content.replace(final)
        if stage.exists():
            shutil.rmtree(stage)
        now = int(time.time())
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            status = db.execute("SELECT status FROM models WHERE id = ?", (model["id"],)).fetchone()
            if not status or status["status"] != "running":
                return
            db.execute(
                """INSERT INTO snapshots (model_id, sha, info, files, total_bytes, file_count, created)
                   VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(model_id, sha) DO UPDATE SET info = excluded.info""",
                (model["id"], commit, json.dumps(info), json.dumps(files),
                 sum(entry["size"] for entry in files.values()), len(files), now),
            )
            db.execute(
                """UPDATE models SET status = 'ready', current_sha = ?, checked_at = ?, due_at = ?,
                   error = NULL, progress_files = total_files WHERE id = ?""",
                (commit, now, now + self.settings.update_interval, model["id"]),
            )

    def fetch_file(self, session, token, model, commit, name, entry, part):
        path = f"/{model['repo']}/resolve/{commit}/{quote(name, safe='/')}"
        size = entry["size"]
        checksum = hashlib.sha256() if entry["lfs"] else hashlib.new("sha1", usedforsecurity=False)
        prefix = b"" if entry["lfs"] else f"blob {size}\0".encode()
        checksum.update(prefix)
        offset = part.stat().st_size if part.exists() else 0
        if offset > size:
            part.unlink()
            offset = 0
        if offset:
            with part.open("rb") as stream:
                for chunk in iter(lambda: stream.read(CHUNK_SIZE), b""):
                    if self.shutdown.is_set():
                        raise DownloadStopped
                    checksum.update(chunk)
        if offset < size or not part.exists():
            with get_http(session, path, token, stream=True, offset=offset) as response:
                if response.status_code == 200 and offset:
                    offset = 0
                    checksum = hashlib.sha256() if entry["lfs"] else hashlib.new("sha1", usedforsecurity=False)
                    checksum.update(prefix)
                elif response.status_code == 206 and response.headers.get("Content-Range") != f"bytes {offset}-{size - 1}/{size}":
                    raise DownloadError("Ungültiger Teil-Download von Hugging Face.")
                next_check = time.monotonic() + 2
                with part.open("ab" if offset else "wb") as stream:
                    for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
                        if self.shutdown.is_set():
                            raise DownloadStopped
                        if time.monotonic() >= next_check:
                            self.check_running(model["id"])
                            next_check = time.monotonic() + 2
                        offset += len(chunk)
                        if offset > size:
                            raise DownloadError("Hugging Face hat mehr Daten als angekündigt geliefert.")
                        stream.write(chunk)
                        checksum.update(chunk)
        if offset != size:
            raise DownloadError("Die Datei wurde unvollständig übertragen. Ein erneuter Versuch setzt den Download fort.")
        if checksum.hexdigest() != entry["etag"]:
            part.unlink(missing_ok=True)
            raise DownloadError("Die Prüfsumme stimmt nicht mit Hugging Face überein. Erneut versuchen.")


def valid_local_file(root: Path, name, size):
    path = root / name
    try:
        return (path.resolve().is_relative_to(root.resolve()) and not path.is_symlink()
                and path.is_file() and path.stat().st_size == size)
    except OSError:
        return False
