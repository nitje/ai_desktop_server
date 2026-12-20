import re
from urllib.parse import unquote, urlsplit


REPO_PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,95}\Z")
COMMIT = re.compile(r"[a-f0-9]{40}\Z")


def username(value):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,39}", value):
        raise ValueError("Der Benutzername braucht 1–40 Zeichen. Erlaubt sind Buchstaben, Ziffern, Punkt, Unterstrich und Bindestrich.")
    return value


def repo_id(value):
    parts = value.split("/")
    if not 1 <= len(parts) <= 2 or any(
        not REPO_PART.fullmatch(part) or part.endswith((".", "-")) or ".." in part or "--" in part
        for part in parts
    ):
        raise ValueError("Bitte eine gültige Modell-ID oder Hugging-Face-Modell-URL eingeben.")
    if len(parts) == 2 and parts[0].lower() in {"datasets", "spaces"}:
        raise ValueError("Hier lassen sich Modell-Repositories hinzufügen.")
    return value


def revision_name(value):
    if not value or len(value) > 200 or any(
        char.isspace() or ord(char) < 32 or char in "\\~^:?*[" for char in value
    ) or ".." in value or "@{" in value or any(
        not part or part.startswith(".") or part.endswith((".", ".lock")) for part in value.split("/")
    ):
        raise ValueError("Diese Git-Revision ist ungültig.")
    return value


def model_source(value, revision):
    value = value.strip()
    if "://" not in value:
        return repo_id(value), revision_name(revision.strip() or "main")
    url = urlsplit(value)
    if url.scheme != "https" or url.netloc.lower() not in {"huggingface.co", "www.huggingface.co"}:
        raise ValueError("Bitte eine HTTPS-Modell-URL von huggingface.co eingeben.")
    parts = url.path.strip("/").split("/")
    for index in (2, 1):
        if len(parts) > index + 1 and parts[index] in {"tree", "blob", "resolve"}:
            return repo_id("/".join(parts[:index])), revision_name(revision.strip() or unquote(parts[index + 1]))
    return repo_id("/".join(parts)), revision_name(revision.strip() or "main")


def file_path(value):
    if not value or len(value.encode("utf-8")) > 4096 or any(
        part in {"", ".", ".."} or len(part.encode("utf-8")) > 255 for part in value.split("/")
    ) or any(ord(char) < 32 or char in "\\:" for char in value):
        raise ValueError("Ungültiger Dateipfad.")
    return value
