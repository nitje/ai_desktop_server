import os
from pathlib import Path
from urllib.parse import urlsplit


def env(name, default=""):
    return os.environ.get(name) or default


def read_secret(path):
    return Path(path).read_text(encoding="utf-8").strip() if path else ""


def write_private(path, data):
    temporary = path.with_name(path.name + ".tmp")
    descriptor = os.open(temporary, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)
    temporary.replace(path)


class Settings:
    def __init__(self):
        self.state = Path(env("STATE_DIR", "/xyz/state")).resolve()
        self.models = Path(env("MODEL_DIR", "/xyz/models")).resolve()
        self.tls = Path(env("TLS_DIR", "/app/zertifikat")).resolve()
        self.version = env("APP_VERSION", "0.0.1")
        self.http_port = int(env("HTTP_PORT", "49002"))
        self.https_port = int(env("HTTPS_PORT", "49003"))
        self.public_https_port = int(env("HOST_HTTPS_PORT", str(self.https_port)))
        if not 1 <= self.public_https_port <= 65535:
            raise ValueError("HOST_HTTPS_PORT muss zwischen 1 und 65535 liegen.")
        if not (1024 <= self.http_port <= 65535 and 1024 <= self.https_port <= 65535):
            raise ValueError("HTTP_PORT und HTTPS_PORT müssen zwischen 1024 und 65535 liegen.")
        if self.http_port == self.https_port:
            raise ValueError("HTTP_PORT und HTTPS_PORT müssen verschieden sein.")
        self.public_url = env("PUBLIC_URL").rstrip("/")
        if self.public_url:
            url = urlsplit(self.public_url)
            if url.scheme != "https" or not url.hostname or url.username or url.password or url.path or url.query or url.fragment:
                raise ValueError("PUBLIC_URL muss eine HTTPS-Adresse mit optionalem Port sein.")
            if url.port is not None and not 1 <= url.port <= 65535:
                raise ValueError("Der Port in PUBLIC_URL ist ungültig.")
        self.tls_san = env("TLS_SAN", "DNS:localhost,IP:127.0.0.1")
        self.username = env("WEB_USERNAME", "admin")
        self.password_file = env("WEB_PASSWORD_FILE")
        self.hf_token_file = env("HF_TOKEN_FILE")
        self.key_file = env("MIRROR_KEY_FILE")
        hours = int(env("AUTO_UPDATE_HOURS", "24"))
        if not 1 <= hours <= 8760:
            raise ValueError("AUTO_UPDATE_HOURS muss zwischen 1 und 8760 liegen.")
        self.update_interval = hours * 3600

    def prepare(self):
        for directory in (self.state, self.models, self.tls):
            directory.mkdir(parents=True, exist_ok=True)
        if any(self.state == directory or self.state.is_relative_to(directory) for directory in (self.models, self.tls)):
            raise ValueError("STATE_DIR muss außerhalb von MODEL_DIR und TLS_DIR liegen.")
        self.state.chmod(0o700)
