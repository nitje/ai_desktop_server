import json
import os
import re
from urllib.parse import quote, unquote

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, Response, StreamingResponse

from .access import APPROVED_MODEL, AVAILABLE, GENERAL_MODELS
from .downloads import CHUNK_SIZE, model_directory
from .validation import COMMIT, file_path, repo_id, revision_name


def download_scope(user):
    if user["role"] == "admin":
        return AVAILABLE, ()
    if user["all_general_models"]:
        return f"{AVAILABLE} AND {GENERAL_MODELS}", ()
    return f"{AVAILABLE} AND m.id = ? AND ({GENERAL_MODELS} OR {APPROVED_MODEL})", (user["model_id"], user["id"])


def problem(status, message, code=None):
    headers = {"X-Error-Code": code, "X-Error-Message": message} if code else {}
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse({"error": message}, status_code=status, headers=headers)


def list_models(store, user, search):
    scope, parameters = download_scope(user)
    with store.db() as db:
        rows = db.execute(
            f"""SELECT m.repo, s.info FROM models m
                JOIN snapshots s ON s.model_id = m.id AND s.sha = m.current_sha
                WHERE {scope} AND instr(lower(m.repo), lower(?)) > 0
                ORDER BY m.repo, m.revision != 'main', m.id""",
            (*parameters, search),
        ).fetchall()
    result = {}
    for row in rows:
        result.setdefault(row["repo"].lower(), json.loads(row["info"]))
    return list(result.values())


def find_snapshot(store, user, repo, revision):
    scope, parameters = download_scope(user)
    with store.db() as db:
        row = db.execute(
            f"""SELECT m.id, m.repo, s.* FROM models m JOIN snapshots s ON s.model_id = m.id
                WHERE {scope} AND m.repo = ? AND
                  ((m.revision = ? AND s.sha = m.current_sha) OR (s.sha = ? AND ?))
                ORDER BY m.revision != ?, m.id LIMIT 1""",
            (*parameters, repo, revision, revision, bool(COMMIT.fullmatch(revision)), revision),
        ).fetchone()
        if row:
            return row, None
        exists = db.execute(
            f"SELECT 1 FROM models m WHERE {scope} AND m.repo = ?",
            (*parameters, repo),
        ).fetchone()
        return None, ("RevisionNotFound" if exists else "RepoNotFound")


def lfs_info(entry):
    return {"oid": entry["etag"], "size": entry["size"], "pointerSize": entry["pointer_size"]}


def tree_file(path, entry):
    result = {"type": "file", "path": path, "oid": entry["oid"], "size": entry["size"]}
    if entry["lfs"]:
        result["lfs"] = lfs_info(entry)
    return result


def tree_entries(files, prefix="", recursive=False):
    directories = set()
    entries = []
    for path, entry in files.items():
        if not path.startswith(prefix):
            continue
        relative = path[len(prefix):]
        if recursive or "/" not in relative:
            entries.append(tree_file(path, entry))
        parts = relative.split("/")[:-1]
        for depth in range(1, (len(parts) if recursive else min(1, len(parts))) + 1):
            directories.add(prefix + "/".join(parts[:depth]))
    entries.extend({"type": "directory", "path": path, "oid": ""} for path in directories)
    return sorted(entries, key=lambda entry: entry["path"])


def range_bounds(value, size):
    match = re.fullmatch(r"bytes=(\d{0,20})-(\d{0,20})", value)
    if not match or not size:
        return None
    left, right = match.groups()
    if left:
        start = int(left)
        end = min(int(right), size - 1) if right else size - 1
        return (start, end) if start <= end else None
    if right and int(right):
        return max(size - int(right), 0), size - 1
    return None


def resolve_file(request, store, snapshot, name, entry):
    size = entry["size"]
    etag = f'"{entry["etag"]}"'
    headers = {
        "ETag": etag,
        "X-Repo-Commit": snapshot["sha"],
        "Accept-Ranges": "bytes",
        "Content-Length": str(size),
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name.rsplit("/", 1)[-1], safe=""),
    }
    if_none_match = {tag.strip().removeprefix("W/") for tag in request.headers.get("If-None-Match", "").split(",")}
    if "*" in if_none_match or etag in if_none_match:
        return Response(status_code=304, headers={key: headers[key] for key in ("ETag", "X-Repo-Commit")})
    root = model_directory(store.settings.models, snapshot) / snapshot["sha"]
    path = root / name
    stream = None
    try:
        if not root.resolve().is_relative_to(store.settings.models) or not path.resolve().is_relative_to(root.resolve()) or path.is_symlink():
            return problem(404, "File not available.", "EntryNotFound")
        stream = path.open("rb")
        if os.fstat(stream.fileno()).st_size != size:
            stream.close()
            return problem(503, "Stored file is incomplete.")
    except OSError:
        if stream is not None:
            stream.close()
        return problem(404, "File not available.", "EntryNotFound")
    start, end = 0, size - 1
    status = 200
    range_header = request.headers.get("Range")
    if range_header and request.headers.get("If-Range", etag) == etag:
        bounds = range_bounds(range_header, size)
        if bounds is None:
            stream.close()
            headers.update({"Content-Range": f"bytes */{size}", "Content-Length": "0"})
            return Response(status_code=416, headers=headers)
        start, end = bounds
        status = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        headers["Content-Length"] = str(end - start + 1)
    if request.method == "HEAD":
        stream.close()
        return Response(status_code=status, headers=headers, media_type="application/octet-stream")

    async def content():
        try:
            await run_in_threadpool(stream.seek, start)
            remaining = end - start + 1
            while remaining:
                data = await run_in_threadpool(stream.read, min(remaining, CHUNK_SIZE))
                if not data:
                    break
                remaining -= len(data)
                yield data
        finally:
            stream.close()

    return StreamingResponse(content(), status_code=status, headers=headers, media_type="application/octet-stream")


def parse_path(request):
    raw_path = request.scope.get("raw_path")
    parts = raw_path.decode("ascii").strip("/").split("/") if raw_path else request.url.path.strip("/").split("/")
    parts = [unquote(part, errors="strict") for part in parts]
    if parts == ["api", "whoami-v2"]:
        return "whoami", "", "", ""
    if parts[:2] == ["api", "models"]:
        parts = parts[2:]
        if not parts:
            return "models", "", "", ""
        for index in (2, 1):
            if len(parts) > index + 1 and parts[index] in {"revision", "tree", "paths-info"}:
                action = parts[index]
                suffix = "/".join(parts[index + 2:])
                if suffix and action != "tree":
                    continue
                return action, repo_id("/".join(parts[:index])), revision_name(parts[index + 1]), file_path(suffix) if suffix else ""
        return "revision", repo_id("/".join(parts)), "main", ""
    for index in (2, 1):
        if len(parts) > index + 2 and parts[index] == "resolve":
            return "resolve", repo_id("/".join(parts[:index])), revision_name(parts[index + 1]), file_path("/".join(parts[index + 2:]))
    return None


def hub_endpoint(store):
    async def endpoint(request):
        try:
            route = parse_path(request)
        except ValueError:
            route = None
        if route is None:
            return problem(404, "Endpoint not found.")
        action, repo, revision, path = route
        allowed = {"POST"} if action == "paths-info" else {"GET", "HEAD"}
        if request.method not in allowed:
            return Response(status_code=405, headers={"Allow": ", ".join(sorted(allowed))})
        authorization = request.headers.get("Authorization")
        if authorization is not None:
            scheme, _, value = authorization.partition(" ")
            user = store.bearer(value) if scheme.lower() == "bearer" else None
        else:
            user = store.session(request.cookies.get("__Host-mirror"))
            if user and user["role"] != "admin":
                user = None
        if user is None:
            return problem(401, "A valid mirror access token is required.")
        if action == "whoami":
            return JSONResponse({
                "type": "user", "name": user["username"], "fullname": user["username"], "orgs": [],
                "auth": {"type": "access_token", "accessToken": {"displayName": "Mirror", "role": "read"}},
            })
        if action == "models":
            items = list_models(store, user, request.query_params.get("search", ""))
            limit = request.query_params.get("limit", "")
            return JSONResponse(items[:int(limit)] if limit.isascii() and limit.isdecimal() and len(limit) < 8 else items)
        snapshot, error = find_snapshot(store, user, repo, revision)
        if not snapshot:
            message = "Revision is not mirrored." if error == "RevisionNotFound" else "Model is not mirrored."
            return problem(404, message, error)
        files = json.loads(snapshot["files"])
        if action == "resolve":
            entry = files.get(path)
            return await run_in_threadpool(resolve_file, request, store, snapshot, path, entry) if entry else problem(404, "File not found.", "EntryNotFound")
        if action == "revision":
            info = json.loads(snapshot["info"])
            info["siblings"] = []
            for name, entry in files.items():
                sibling = {"rfilename": name, "size": entry["size"], "blobId": entry["oid"]}
                if entry["lfs"]:
                    sibling["lfs"] = {"sha256": entry["etag"], "size": entry["size"], "pointerSize": entry["pointer_size"]}
                info["siblings"].append(sibling)
            return JSONResponse(info)
        if action == "tree":
            entries = tree_entries(files, path + "/" if path else "", request.query_params.get("recursive") == "true")
            return JSONResponse(entries) if entries or not path else problem(404, "Folder not found.", "EntryNotFound")
        content_type = request.headers.get("Content-Type", "").partition(";")[0].strip().lower()
        try:
            if content_type == "application/json":
                paths = (await request.json()).get("paths", [])
            else:
                async with request.form(max_fields=1000, max_files=0) as form:
                    paths = form.getlist("paths")
            if not isinstance(paths, list) or not all(isinstance(item, str) for item in paths):
                raise ValueError
            paths = [file_path(item) for item in paths]
        except (ValueError, AttributeError):
            return problem(400, "Invalid paths.")
        folders = {entry["path"]: entry for entry in tree_entries(files, recursive=True) if entry["type"] == "directory"}
        return JSONResponse([tree_file(path, files[path]) if path in files else folders[path]
                             for path in paths if path in files or path in folders])
    return endpoint
