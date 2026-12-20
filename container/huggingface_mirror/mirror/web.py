import json
import re
import secrets
import sqlite3
import threading
import time
from collections import OrderedDict, deque
from pathlib import Path
from urllib.parse import quote

from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.routing import Route

from .access import ACCESS_LABELS, AVAILABLE, USER_CATALOG
from .downloads import model_directory
from .store import PASSWORDS, SESSION_AGE, digest
from .validation import model_source, username


PASSWORD_MIN = 12
COOKIE = "__Host-mirror"
LOGIN_COOKIE = "__Host-mirror-login"
TEMPLATES = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"), autoescape=select_autoescape(("html",))
)
STATUS = {
    "queued": "Wartet", "running": "Lädt", "ready": "Bereit", "failed": "Fehler", "deleting": "Wird gelöscht",
}
REQUEST_STATUS = {
    "pending": "Freigabe ausstehend", "approved": "Freigegeben",
    "denied": "Antrag abgelehnt", "revoked": "Freigabe entzogen",
}
ACCESS_ACTIONS = {
    "access_approve": ("pending", "approved"),
    "access_deny": ("pending", "denied"),
    "access_revoke": ("approved", "revoked"),
}
NOTICES = {
    "queued": "Modell wurde in die Warteschlange aufgenommen.",
    "saved": "Änderungen gespeichert.",
    "refresh": "Aktualisierung eingeplant.",
    "delete": "Modell wird gelöscht.",
    "password": "Passwort geändert. Bitte erneut anmelden.",
    "revoked": "Zugangstoken widerrufen.",
    "requested": "Modellzugriff wurde beantragt.",
    "approved": "Modellzugriff wurde freigegeben.",
    "denied": "Antrag auf Modellzugriff wurde abgelehnt.",
    "access_revoked": "Modellfreigabe und zugehörige Zugangstokens wurden widerrufen.",
}


def date(value):
    return time.strftime("%d.%m.%Y um %H:%M", time.localtime(value)) if value else "–"


def readable_size(value):
    value = value or 0
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:d} {unit}" if unit == "B" else f"{value:.1f} {unit}".replace(".", ",")
        value /= 1024


TEMPLATES.filters.update(date=date, filesize=readable_size, urlquote=lambda value: quote(value, safe=""))
TEMPLATES.globals.update(access_labels=ACCESS_LABELS, request_statuses=REQUEST_STATUS)


class LoginThrottle:
    def __init__(self):
        self.lock = threading.Lock()
        self.attempts = OrderedDict()
        self.work = threading.BoundedSemaphore(4)

    def reserve(self, address):
        now = time.monotonic()
        with self.lock:
            retries = self.attempts.setdefault(address, deque(maxlen=8))
            self.attempts.move_to_end(address)
            if len(self.attempts) > 2048:
                self.attempts.popitem(last=False)
            while retries and retries[0] <= now - 300:
                retries.popleft()
            if len(retries) >= 8 or not self.work.acquire(blocking=False):
                return False
            retries.append(now)
            return True


def notice(location, kind):
    path, _, fragment = location.partition("#")
    return RedirectResponse(f"{path}?notice={kind}" + (f"#{fragment}" if fragment else ""), status_code=303)


def set_cookie(response, name, value, max_age):
    response.set_cookie(name, value, max_age=max_age, secure=True, httponly=True, samesite="strict", path="/")


def matches(first, second):
    return secrets.compare_digest(first.encode(), second.encode())


def password_value(value):
    if not PASSWORD_MIN <= len(value) <= 1024:
        raise ValueError(f"Das Passwort muss zwischen {PASSWORD_MIN} und 1024 Zeichen lang sein.")
    return value


def label_value(value):
    value = value.strip()
    if not 1 <= len(value) <= 80:
        raise ValueError("Die Bezeichnung muss zwischen 1 und 80 Zeichen lang sein.")
    return value


class Web:
    def __init__(self, store, worker):
        self.store = store
        self.worker = worker
        self.throttle = LoginThrottle()

    def routes(self):
        return [
            Route("/", self.home), Route("/login", self.login, methods=["GET", "POST"]),
            Route("/logout", self.logout, methods=["POST"]),
            Route("/modelle", self.home), Route("/modelle", self.add_model, methods=["POST"]),
            Route("/modelle/{id:int}", self.model), Route("/modelle/{id:int}", self.edit_model, methods=["POST"]),
            Route("/konto", self.account), Route("/konto", self.edit_account, methods=["POST"]),
            Route("/verwaltung", self.admin), Route("/verwaltung", self.edit_admin, methods=["POST"]),
        ]

    def render(self, request, template, *, user=None, status=200, **values):
        return HTMLResponse(TEMPLATES.get_template(template).render(
            user=user, version=self.store.settings.version,
            notice=NOTICES.get(request.query_params.get("notice")), statuses=STATUS, **values,
        ), status_code=status)

    def user(self, request, *, admin=False):
        user = self.store.session(request.cookies.get(COOKIE))
        if user is None:
            raise HTTPException(303, headers={"Location": "/login"})
        if admin and user["role"] != "admin":
            raise HTTPException(403, "Diese Funktion benötigt Administratorrechte.")
        return user

    async def form(self, request, csrf):
        async with request.form(max_fields=30, max_files=0) as fields:
            form = dict(fields)
        if not matches(form.get("csrf", ""), csrf):
            raise HTTPException(403, "Die Sitzung ist abgelaufen. Bitte die Seite neu laden.")
        return form

    async def login(self, request):
        if request.method == "GET":
            user = self.store.session(request.cookies.get(COOKIE))
            if user:
                return RedirectResponse("/", status_code=303)
            return self.login_page(request)
        nonce = request.cookies.get(LOGIN_COOKIE)
        if not nonce:
            return self.login_page(request, "Bitte das Formular erneut absenden.", status=403)
        form = await self.form(request, nonce)
        address = request.client.host if request.client else ""
        if not self.throttle.reserve(address):
            return self.login_page(request, "Zu viele Anmeldeversuche. Bitte später erneut versuchen.", status=429)
        name, password = form.get("username", ""), form.get("password", "")
        try:
            session = await run_in_threadpool(self.store.login, name, password) if len(name) <= 40 and len(password) <= 1024 else None
        finally:
            self.throttle.work.release()
        if session is None:
            return self.login_page(request, "Benutzername oder Passwort ist ungültig.", status=401)
        response = RedirectResponse("/", status_code=303)
        set_cookie(response, COOKIE, session, SESSION_AGE)
        set_cookie(response, LOGIN_COOKIE, "", 0)
        return response

    def login_page(self, request, error=None, status=200):
        nonce = secrets.token_urlsafe(24)
        response = self.render(request, "login.html", error=error, nonce=nonce, status=status)
        set_cookie(response, LOGIN_COOKIE, nonce, 900)
        return response

    async def logout(self, request):
        user = self.user(request)
        await self.form(request, user["csrf"])
        with self.store.db() as db:
            db.execute("DELETE FROM sessions WHERE digest = ?", (digest(request.cookies[COOKIE]),))
        response = RedirectResponse("/login", status_code=303)
        set_cookie(response, COOKIE, "", 0)
        return response

    def sources(self, db):
        return db.execute("SELECT id, label FROM upstream_tokens ORDER BY label").fetchall()

    def home(self, request):
        user = self.user(request)
        sql = "1" if user["role"] == "admin" else USER_CATALOG
        with self.store.db() as db:
            models = db.execute(
                f"""SELECT m.*, s.total_bytes, s.file_count FROM models m LEFT JOIN snapshots s
                    ON m.id = s.model_id AND m.current_sha = s.sha WHERE {sql} ORDER BY m.id DESC""",
            ).fetchall()
            tokens = self.sources(db) if user["role"] == "admin" else []
            limit = db.execute("SELECT value FROM preferences WHERE key = 'rate_limit_until'").fetchone()
        return self.render(
            request, "models.html", user=user, page="models", models=models, upstream=tokens,
            secret_token=bool(self.store.settings.hf_token_file),
            pause_until=limit["value"] if limit and limit["value"] > time.time() else None,
            refresh=any(model["status"] in {"queued", "running", "deleting"} for model in models),
        )

    def get_model(self, db, model_id, user):
        sql = "1" if user["role"] == "admin" else USER_CATALOG
        model = db.execute(f"SELECT m.* FROM models m WHERE m.id = ? AND {sql}", (model_id,)).fetchone()
        if model is None:
            raise HTTPException(404, "Modell nicht gefunden.")
        return model

    def model(self, request):
        user = self.user(request)
        is_admin = user["role"] == "admin"
        with self.store.db() as db:
            model = self.get_model(db, request.path_params["id"], user)
            snapshot = db.execute(
                "SELECT * FROM snapshots WHERE model_id = ? AND sha = ?", (model["id"], model["current_sha"]),
            ).fetchone()
            releases = db.execute(
                "SELECT sha, created FROM snapshots WHERE model_id = ? ORDER BY created DESC", (model["id"],),
            ).fetchall() if is_admin else []
            upstream = self.sources(db) if is_admin else []
            access_request = db.execute(
                "SELECT status FROM model_access_requests WHERE user_id = ? AND model_id = ?",
                (user["id"], model["id"]),
            ).fetchone() if model["access"] == "approval" and not is_admin else None
        return self.render(
            request, "model.html", user=user, page="models", model=model, snapshot=snapshot,
            files=sorted(json.loads(snapshot["files"]).items()) if snapshot else [], releases=releases,
            directory=model_directory(self.store.settings.models, model).name,
            secret_token=bool(self.store.settings.hf_token_file),
            upstream=upstream, refresh=model["status"] in {"queued", "running", "deleting"},
            access_status=access_request["status"] if access_request else None,
        )

    def model_settings(self, db, form):
        selected = form.get("token", "")
        use_secret = selected == "secret"
        token = None
        if use_secret and not self.store.settings.hf_token_file:
            raise ValueError("Für dieses Projekt ist keine HF-Secret-Datei eingerichtet.")
        if selected and not use_secret:
            if not selected.isdecimal() or len(selected) > 15:
                raise ValueError("Ungültiger Hugging-Face-Token.")
            token = int(selected)
            if not db.execute("SELECT id FROM upstream_tokens WHERE id = ?", (token,)).fetchone():
                raise ValueError("Dieser Hugging-Face-Token existiert nicht mehr.")
        access = form.get("access", "auto")
        if access not in ACCESS_LABELS:
            raise ValueError("Ungültige Modellfreigabe.")
        return token, use_secret, access, "auto_update" in form

    async def add_model(self, request):
        user = self.user(request, admin=True)
        form = await self.form(request, user["csrf"])
        try:
            repo, revision = model_source(form.get("source", ""), form.get("revision", ""))
            with self.store.db() as db:
                db.execute("BEGIN IMMEDIATE")
                options = self.model_settings(db, form)
                result = db.execute(
                    "INSERT INTO models (repo, revision, token_id, use_secret, access, auto_update) VALUES (?, ?, ?, ?, ?, ?)",
                    (repo, revision, *options),
                )
        except sqlite3.IntegrityError as error:
            raise HTTPException(409, "Dieses Modell mit dieser Revision ist bereits vorhanden.") from error
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        self.worker.wake.set()
        return notice(f"/modelle/{result.lastrowid}", "queued")

    async def edit_model(self, request):
        user = self.user(request, admin=True)
        form = await self.form(request, user["csrf"])
        model_id = request.path_params["id"]
        action = form.get("action")
        try:
            with self.store.db() as db:
                db.execute("BEGIN IMMEDIATE")
                model = self.get_model(db, model_id, user)
                if model["status"] == "deleting":
                    raise HTTPException(409, "Dieses Modell wird bereits gelöscht.")
                if action == "delete":
                    db.execute("UPDATE models SET status = 'deleting', due_at = 0, error = NULL WHERE id = ?", (model_id,))
                elif action == "refresh":
                    if model["status"] == "running":
                        raise HTTPException(409, "Das Modell wird gerade geladen.")
                    db.execute("UPDATE models SET status = 'queued', due_at = 0, error = NULL WHERE id = ?", (model_id,))
                elif action == "settings":
                    token, use_secret, access, auto_update = self.model_settings(db, form)
                    db.execute(
                        "UPDATE models SET token_id = ?, use_secret = ?, access = ?, auto_update = ? WHERE id = ?",
                        (token, use_secret, access, auto_update, model_id),
                    )
                    if model["access"] != access:
                        if model["access"] == "approval":
                            db.execute("DELETE FROM model_access_requests WHERE model_id = ?", (model_id,))
                        if access == "approval":
                            db.execute("DELETE FROM access_tokens WHERE model_id = ?", (model_id,))
                else:
                    raise ValueError("Unbekannte Aktion.")
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        self.worker.wake.set()
        if action == "delete":
            return notice("/", "delete")
        return notice(f"/modelle/{model_id}", "refresh" if action == "refresh" else "saved")

    def account(self, request, created_token=None):
        user = self.user(request)
        with self.store.db() as db:
            tokens = db.execute(
                """SELECT t.id, t.label, t.created, t.model_id, t.all_general_models, m.repo, m.revision FROM access_tokens t
                   LEFT JOIN models m ON m.id = t.model_id WHERE t.user_id = ? ORDER BY t.id DESC""",
                (user["id"],),
            ).fetchall()
            approval_models = db.execute(
                f"""SELECT m.id, m.repo, m.revision, a.status AS access_status FROM models m
                    LEFT JOIN model_access_requests a ON a.model_id = m.id AND a.user_id = ?
                    WHERE {AVAILABLE} AND m.access = 'approval' ORDER BY m.repo, m.revision""",
                (user["id"],),
            ).fetchall() if user["role"] == "user" else []
        return self.render(
            request, "account.html", user=user, page="account", tokens=tokens, token=created_token,
            approval_models=approval_models,
            endpoint=self.store.settings.public_url or str(request.base_url).rstrip("/"),
        )

    async def edit_account(self, request):
        user = self.user(request)
        form = await self.form(request, user["csrf"])
        action = form.get("action")
        try:
            if action == "create":
                model_id = None
                if user["role"] == "user" and form.get("model_id"):
                    model_id = self.get_target(form, "model_id")
                token = self.store.new_token(user["id"], label_value(form.get("label", "")), model_id)
                if token is None:
                    raise HTTPException(403, "Für dieses Modell liegt keine Downloadfreigabe vor.")
                return self.account(request, token)
            if action == "request_access":
                self.request_access(user, self.get_target(form, "model_id"))
                return notice("/konto#freigaben", "requested")
            if action == "revoke":
                with self.store.db() as db:
                    db.execute("DELETE FROM access_tokens WHERE id = ? AND user_id = ?", (form.get("id"), user["id"]))
                return notice("/konto", "revoked")
            if action == "password":
                new = password_value(form.get("password", ""))
                with self.store.db() as db:
                    entry = db.execute("SELECT password FROM users WHERE id = ?", (user["id"],)).fetchone()
                old = form.get("current", "")
                if len(old) > 1024 or not await run_in_threadpool(self.store.matches, entry["password"], old):
                    raise ValueError("Das aktuelle Passwort ist ungültig.")
                new_hash = await run_in_threadpool(PASSWORDS.hash, new)
                if not self.store.change_password(user["id"], new_hash, entry["password"]):
                    raise HTTPException(409, "Das Passwort wurde zwischenzeitlich geändert.")
                response = notice("/login", "password")
                set_cookie(response, COOKIE, "", 0)
                return response
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        raise HTTPException(400, "Unbekannte Aktion.")

    def request_access(self, user, model_id):
        if user["role"] != "user":
            raise HTTPException(403, "Modellanträge sind für Benutzerkonten vorgesehen.")
        with self.store.db() as db:
            result = db.execute(
                f"""INSERT INTO model_access_requests (user_id, model_id, status)
                    SELECT u.id, m.id, 'pending' FROM users u CROSS JOIN models m
                    WHERE u.id = ? AND u.active = 1 AND u.role = 'user' AND m.id = ?
                      AND {AVAILABLE} AND m.access = 'approval'
                    ON CONFLICT(user_id, model_id) DO UPDATE SET status = 'pending'
                    WHERE model_access_requests.status IN ('denied', 'revoked')""",
                (user["id"], model_id),
            )
            if not result.rowcount:
                raise HTTPException(409, "Ein Antrag ist für dieses Modell derzeit nicht möglich.")

    def admin(self, request):
        user = self.user(request, admin=True)
        access_requests = {}
        with self.store.db() as db:
            users = db.execute("SELECT id, username, role, active FROM users ORDER BY id").fetchall()
            for entry in db.execute(
                f"""SELECT a.user_id, a.status, m.id AS model_id, m.repo, m.revision
                    FROM model_access_requests a JOIN models m ON m.id = a.model_id
                    WHERE {AVAILABLE} AND m.access = 'approval'
                    ORDER BY a.status != 'pending', m.repo, m.revision""",
            ):
                access_requests.setdefault(entry["user_id"], []).append(entry)
            upstream = db.execute(
                """SELECT t.id, t.label, (SELECT count(*) FROM models WHERE token_id = t.id) AS assigned
                   FROM upstream_tokens t ORDER BY t.label""",
            ).fetchall()
        return self.render(request, "admin.html", user=user, page="admin", users=users, upstream=upstream,
                           access_requests=access_requests, secret_token=bool(self.store.settings.hf_token_file))

    async def edit_admin(self, request):
        user = self.user(request, admin=True)
        form = await self.form(request, user["csrf"])
        action = form.get("action", "")
        try:
            if action in ACCESS_ACTIONS:
                previous, status = ACCESS_ACTIONS[action]
                target = self.get_target(form)
                self.review_access(target, self.get_target(form, "model_id"), previous, status)
                return notice(f"/verwaltung#benutzer-{target}", "access_revoked" if status == "revoked" else status)
            if action.startswith("source_"):
                self.edit_source(action, form)
                return notice("/verwaltung#hf", "saved")
            if action == "user_create":
                name = username(form.get("username", "").strip())
                role = form.get("role")
                if role not in {"admin", "user"}:
                    raise ValueError("Ungültige Rolle.")
                password_hash = await run_in_threadpool(PASSWORDS.hash, password_value(form.get("password", "")))
                with self.store.db() as db:
                    db.execute("INSERT INTO users (username, password, role) VALUES (?, ?, ?)", (name, password_hash, role))
            elif action == "user_reset":
                target = self.get_target(form)
                if target == user["id"]:
                    raise ValueError("Das eigene Passwort lässt sich im Konto ändern.")
                password_hash = await run_in_threadpool(PASSWORDS.hash, password_value(form.get("password", "")))
                if not self.store.change_password(target, password_hash):
                    raise HTTPException(404, "Konto nicht gefunden.")
            elif action == "user_toggle":
                self.toggle_user(user["id"], self.get_target(form))
            else:
                raise ValueError("Unbekannte Aktion.")
        except sqlite3.IntegrityError as error:
            raise HTTPException(409, "Dieser Name wird bereits verwendet.") from error
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        return notice("/verwaltung#benutzer", "saved")

    @staticmethod
    def get_target(form, field="id"):
        value = form.get(field, "")
        if not value.isascii() or not value.isdecimal() or len(value) > 15:
            raise ValueError("Ungültige ID.")
        return int(value)

    def review_access(self, user_id, model_id, previous, status):
        with self.store.db() as db:
            result = db.execute(
                f"""UPDATE model_access_requests SET status = ?
                    WHERE user_id = ? AND model_id = ? AND status = ?
                      AND EXISTS (SELECT 1 FROM users u WHERE u.id = model_access_requests.user_id AND u.active = 1 AND u.role = 'user')
                      AND EXISTS (SELECT 1 FROM models m WHERE m.id = model_access_requests.model_id AND {AVAILABLE} AND m.access = 'approval')""",
                (status, user_id, model_id, previous),
            )
            if not result.rowcount:
                raise HTTPException(409, "Dieser Antrag kann im aktuellen Zustand nicht bearbeitet werden.")
            if status == "revoked":
                db.execute("DELETE FROM access_tokens WHERE user_id = ? AND model_id = ?", (user_id, model_id))

    def toggle_user(self, acting_id, target):
        if acting_id == target:
            raise ValueError("Das eigene Konto lässt sich nicht deaktivieren.")
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            acting = db.execute("SELECT active FROM users WHERE id = ?", (acting_id,)).fetchone()
            entry = db.execute("SELECT active FROM users WHERE id = ?", (target,)).fetchone()
            if not acting or not acting["active"]:
                raise HTTPException(403, "Die Sitzung ist abgelaufen.")
            if not entry:
                raise HTTPException(404, "Konto nicht gefunden.")
            db.execute("UPDATE users SET active = ? WHERE id = ?", (not entry["active"], target))
            if entry["active"]:
                db.execute("DELETE FROM sessions WHERE user_id = ?", (target,))
                db.execute("DELETE FROM access_tokens WHERE user_id = ?", (target,))

    def edit_source(self, action, form):
        with self.store.db() as db:
            if action == "source_delete":
                target = self.get_target(form)
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM models WHERE token_id = ?", (target,)).fetchone():
                    raise ValueError("Bitte den Token zuerst bei allen zugeordneten Modellen ersetzen.")
                db.execute("DELETE FROM upstream_tokens WHERE id = ?", (target,))
                return
            token = form.get("token", "").strip()
            if not re.fullmatch(r"hf_[a-zA-Z0-9_-]{8,500}", token):
                raise ValueError("Bitte einen Hugging-Face-Zugriffstoken mit dem Präfix hf_ angeben.")
            encrypted = self.store.cipher.encrypt(token.encode())
            if action == "source_create":
                db.execute("INSERT INTO upstream_tokens (label, encrypted) VALUES (?, ?)", (label_value(form.get("label", "")), encrypted))
            elif action == "source_rotate":
                result = db.execute("UPDATE upstream_tokens SET encrypted = ? WHERE id = ?", (encrypted, self.get_target(form)))
                if not result.rowcount:
                    raise HTTPException(404, "Token nicht gefunden.")
            else:
                raise ValueError("Unbekannte Aktion.")
