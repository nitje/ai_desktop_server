import hashlib
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from cryptography.fernet import Fernet

from .access import APPROVED_MODEL, AVAILABLE
from .settings import read_secret, write_private


MODELS_TABLE = """
CREATE TABLE IF NOT EXISTS {table} (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo TEXT NOT NULL COLLATE NOCASE,
    revision TEXT NOT NULL,
    token_id INTEGER REFERENCES upstream_tokens(id),
    use_secret INTEGER NOT NULL DEFAULT 0,
    access TEXT NOT NULL DEFAULT 'auto' CHECK (access IN ('auto', 'admin', 'users', 'approval')),
    restricted INTEGER NOT NULL DEFAULT 1,
    auto_update INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'queued',
    current_sha TEXT,
    checked_at INTEGER,
    due_at INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    progress_files INTEGER NOT NULL DEFAULT 0,
    total_files INTEGER NOT NULL DEFAULT 0,
    UNIQUE (repo, revision)
);
"""

GENERAL_SCOPE_COLUMN = (
    "all_general_models INTEGER NOT NULL DEFAULT 0 "
    "CHECK (all_general_models IN (0, 1) AND (all_general_models = 0 OR model_id IS NULL))"
)

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin', 'user')),
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS sessions (
    digest TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    csrf TEXT NOT NULL,
    expires INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS access_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    label TEXT NOT NULL,
    digest TEXT NOT NULL UNIQUE,
    created INTEGER NOT NULL,
    model_id INTEGER REFERENCES models(id) ON DELETE CASCADE,
    {GENERAL_SCOPE_COLUMN}
);
CREATE TABLE IF NOT EXISTS upstream_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL UNIQUE COLLATE NOCASE,
    encrypted BLOB NOT NULL
);
""" + MODELS_TABLE.format(table="models") + """
CREATE TABLE IF NOT EXISTS model_access_requests (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    model_id INTEGER NOT NULL REFERENCES models(id) ON DELETE CASCADE,
    status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'denied', 'revoked')),
    PRIMARY KEY (user_id, model_id)
);
CREATE INDEX IF NOT EXISTS model_access_requests_model ON model_access_requests(model_id);
CREATE TABLE IF NOT EXISTS snapshots (
    model_id INTEGER NOT NULL REFERENCES models(id) ON DELETE CASCADE,
    sha TEXT NOT NULL,
    info TEXT NOT NULL,
    files TEXT NOT NULL,
    total_bytes INTEGER NOT NULL,
    file_count INTEGER NOT NULL,
    created INTEGER NOT NULL,
    PRIMARY KEY (model_id, sha)
);
CREATE TABLE IF NOT EXISTS preferences (
    key TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);
"""

SESSION_AGE = 12 * 3600
PASSWORDS = PasswordHasher(time_cost=3, memory_cost=32768, parallelism=1)
DUMMY_HASH = PASSWORDS.hash(secrets.token_urlsafe(24))


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class Store:
    def __init__(self, settings):
        self.settings = settings
        self.path = settings.state / "mirror.sqlite3"
        self.bootstrap = settings.state / "admin-password"
        key_path = settings.state / "mirror.key"
        if settings.key_file:
            key = read_secret(settings.key_file).encode("ascii")
        else:
            if not key_path.exists():
                if self.path.exists():
                    raise ValueError("Der Verschlüsselungsschlüssel für den vorhandenen Zustand fehlt.")
                write_private(key_path, Fernet.generate_key() + b"\n")
            key = key_path.read_bytes().strip()
        self.cipher = Fernet(key)
        with self.db() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(SCHEMA)
            self.migrate_access(db)
            db.execute("CREATE INDEX IF NOT EXISTS access_tokens_model ON access_tokens(model_id)")
            db.execute("UPDATE models SET status = 'queued' WHERE status = 'running'")
            db.execute("DELETE FROM sessions WHERE expires <= ?", (int(time.time()),))
            if not db.execute("SELECT id FROM users LIMIT 1").fetchone():
                self.initialize_admin(db)
            elif self.bootstrap.exists():
                password_hash = db.execute("SELECT password FROM users WHERE id = 1").fetchone()
                if not password_hash or not self.matches(password_hash["password"], read_secret(self.bootstrap)):
                    self.bootstrap.unlink()

    @staticmethod
    def migrate_access(db):
        model_schema = db.execute("SELECT sql FROM sqlite_master WHERE name = 'models'").fetchone()["sql"]
        upgrade_models = "'approval'" not in model_schema
        token_columns = {column["name"] for column in db.execute("PRAGMA table_info(access_tokens)")}
        add_model_scope = "model_id" not in token_columns
        add_general_scope = "all_general_models" not in token_columns
        if not (upgrade_models or add_model_scope or add_general_scope):
            return

        # SQLite needs a table rebuild to extend a CHECK constraint. Keep the
        # referencing snapshots in place and preserve IDs of deleted models.
        db.execute("PRAGMA foreign_keys = OFF")
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                if upgrade_models:
                    seq = db.execute("SELECT seq FROM sqlite_sequence WHERE name = 'models'").fetchone()
                    db.execute(MODELS_TABLE.format(table="models_upgrade"))
                    db.execute("INSERT INTO models_upgrade SELECT * FROM models")
                    db.execute("DROP TABLE models")
                    db.execute("ALTER TABLE models_upgrade RENAME TO models")
                    if seq is not None:
                        db.execute("DELETE FROM sqlite_sequence WHERE name = 'models'")
                        db.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('models', ?)", (seq["seq"],))
                if add_model_scope:
                    db.execute("ALTER TABLE access_tokens ADD COLUMN model_id INTEGER REFERENCES models(id) ON DELETE CASCADE")
                if add_general_scope:
                    db.execute(f"ALTER TABLE access_tokens ADD COLUMN {GENERAL_SCOPE_COLUMN}")
                if db.execute("PRAGMA foreign_key_check").fetchone():
                    raise sqlite3.IntegrityError("Verweise in der Mirror-Datenbank sind ungültig.")
        finally:
            db.execute("PRAGMA foreign_keys = ON")

    def initialize_admin(self, db):
        from .validation import username

        name = username(self.settings.username)
        password = read_secret(self.settings.password_file) if self.settings.password_file else os.environ.get("WEB_PASSWORD", "")
        if self.settings.password_file and not password:
            raise ValueError("WEB_PASSWORD_FILE darf nicht leer sein.")
        if not password:
            password = read_secret(self.bootstrap) if self.bootstrap.exists() else secrets.token_urlsafe(24)
            write_private(self.bootstrap, (password + "\n").encode())
        elif not 12 <= len(password) <= 1024:
            raise ValueError("Das Startpasswort muss zwischen 12 und 1024 Zeichen enthalten.")
        else:
            self.bootstrap.unlink(missing_ok=True)
        db.execute("INSERT INTO users (username, password, role) VALUES (?, ?, 'admin')", (name, PASSWORDS.hash(password)))

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def matches(password_hash, password):
        try:
            return PASSWORDS.verify(password_hash, password)
        except VerifyMismatchError:
            return False

    def login(self, name, password):
        with self.db() as db:
            user = db.execute("SELECT * FROM users WHERE username = ? AND active = 1", (name,)).fetchone()
        if not self.matches(user["password"] if user else DUMMY_HASH, password) or not user:
            return None
        return self.new_session(user["id"], user["password"])

    def new_session(self, user_id, password_hash):
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        now = int(time.time())
        with self.db() as db:
            db.execute("DELETE FROM sessions WHERE expires <= ?", (now,))
            result = db.execute(
                """INSERT INTO sessions (digest, user_id, csrf, expires)
                   SELECT ?, id, ?, ? FROM users WHERE id = ? AND active = 1 AND password = ?""",
                (digest(token), csrf, now + SESSION_AGE, user_id, password_hash),
            )
        return token if result.rowcount else None

    def session(self, value):
        if not value or len(value) > 100:
            return None
        with self.db() as db:
            return db.execute(
                """SELECT users.id, users.username, users.role, sessions.csrf FROM sessions
                   JOIN users ON users.id = sessions.user_id
                   WHERE digest = ? AND expires > ? AND active = 1""",
                (digest(value), int(time.time())),
            ).fetchone()

    def bearer(self, value):
        if not value.startswith("hfm_") or len(value) > 100:
            return None
        with self.db() as db:
            return db.execute(
                """SELECT users.id, users.username, users.role, access_tokens.model_id, access_tokens.all_general_models
                   FROM access_tokens
                   JOIN users ON users.id = access_tokens.user_id
                   WHERE digest = ? AND active = 1
                     AND (users.role = 'admin' OR access_tokens.model_id IS NOT NULL OR access_tokens.all_general_models = 1)""",
                (digest(value),),
            ).fetchone()

    def new_token(self, user_id, label, model_id=None):
        token = "hfm_" + secrets.token_urlsafe(32)
        values = (label, digest(token), int(time.time()), user_id)
        with self.db() as db:
            if model_id is None:
                result = db.execute(
                    """INSERT INTO access_tokens (user_id, label, digest, created, all_general_models)
                       SELECT id, ?, ?, ?, role = 'user' FROM users WHERE id = ? AND active = 1""",
                    values,
                )
            else:
                result = db.execute(
                    f"""INSERT INTO access_tokens (user_id, label, digest, created, model_id)
                        SELECT u.id, ?, ?, ?, m.id FROM users u CROSS JOIN models m
                        WHERE u.id = ? AND u.role = 'user' AND u.active = 1
                          AND m.id = ? AND {AVAILABLE} AND {APPROVED_MODEL}""",
                    (*values, model_id, user_id),
                )
        return token if result.rowcount else None

    def change_password(self, user_id, new_hash, expected_hash=None):
        with self.db() as db:
            result = db.execute(
                "UPDATE users SET password = ? WHERE id = ? AND (? IS NULL OR password = ?)",
                (new_hash, user_id, expected_hash, expected_hash),
            )
            if not result.rowcount:
                return False
            db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        if user_id == 1:
            self.bootstrap.unlink(missing_ok=True)
        return True
