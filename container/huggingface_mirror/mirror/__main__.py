import asyncio
import logging
import os
import re
import ssl
import sys
from contextlib import contextmanager
from pathlib import Path
from urllib.request import urlopen

import uvicorn
from filelock import FileLock
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .downloads import Worker
from .hub import hub_endpoint
from .settings import Settings
from .store import Store
from .tls import prepare_tls
from .web import Web


SECURITY_HEADERS = {
    b"cache-control": b"private, no-store",
    b"content-security-policy": b"default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    b"x-content-type-options": b"nosniff",
    b"referrer-policy": b"no-referrer",
}


class RequestPolicy:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_headers(message):
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                for name, value in SECURITY_HEADERS.items():
                    if not any(existing == name for existing, _ in headers):
                        headers.append((name, value))
            await send(message)

        if scope["method"] == "POST":
            body = bytearray()
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                body.extend(message.get("body", b""))
                if len(body) > 1024 * 1024:
                    return await PlainTextResponse("Formular zu groß.", status_code=413)(scope, receive, send_headers)
                if not message.get("more_body"):
                    break
            original_receive = receive
            replayed = False

            async def receive():
                nonlocal replayed
                if replayed:
                    return await original_receive()
                replayed = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, receive, send_headers)


def applications(settings, store, worker):
    web = Web(store, worker)

    async def health(_request):
        with store.db() as db:
            db.execute("SELECT id FROM users LIMIT 1").fetchone()
        return JSONResponse({"status": "ok"}) if worker.thread.is_alive() else JSONResponse({"status": "unavailable"}, 503)

    async def web_error(request, error):
        if 300 <= error.status_code < 400:
            return Response(status_code=error.status_code, headers=error.headers)
        user = store.session(request.cookies.get("__Host-mirror"))
        detail = error.detail if isinstance(error.detail, str) else "Die Anfrage ist fehlgeschlagen."
        return web.render(request, "error.html", user=user, status=error.status_code, error=detail)

    async def redirect(request):
        if request.method not in {"GET", "HEAD"} or "Authorization" in request.headers:
            return PlainTextResponse("Bitte direkt HTTPS verwenden.", status_code=400)
        try:
            hostname = request.url.hostname or ""
        except ValueError:
            return PlainTextResponse("Ungültiger Host.", status_code=400)
        if not re.fullmatch(r"[a-zA-Z0-9.:-]+", hostname):
            return PlainTextResponse("Ungültiger Host.", status_code=400)
        if ":" in hostname:
            hostname = f"[{hostname}]"
        port = f":{settings.public_https_port}" if settings.public_https_port != 443 else ""
        origin = settings.public_url or f"https://{hostname}{port}"
        path = request.scope.get("raw_path", b"/").decode("ascii")
        query = request.scope.get("query_string", b"").decode("ascii")
        return RedirectResponse(origin + path + (f"?{query}" if query else ""), status_code=308)

    def all_methods(handler):
        return Route("/{path:path}", handler, methods=["GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"])

    https_app = Starlette(
        routes=[
            Route("/healthz", health),
            Mount("/static", app=StaticFiles(directory=Path(__file__).parent / "static")),
            *web.routes(),
            all_methods(hub_endpoint(store)),
        ],
        exception_handlers={HTTPException: web_error},
    )
    return RequestPolicy(https_app), Starlette(routes=[all_methods(redirect)])


class RedirectServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self):
        yield


async def serve(settings, store, cert, key):
    worker = Worker(store)
    https_app, http_app = applications(settings, store, worker)
    common = {"host": "0.0.0.0", "proxy_headers": False, "access_log": False, "timeout_graceful_shutdown": 5}
    https = uvicorn.Server(uvicorn.Config(
        https_app, port=settings.https_port, ssl_certfile=str(cert), ssl_keyfile=str(key), **common,
    ))
    http = RedirectServer(uvicorn.Config(http_app, port=settings.http_port, **common))
    with https.config.bind_socket() as https_socket, http.config.bind_socket() as http_socket:
        worker.start()
        try:
            tasks = [asyncio.create_task(https.serve(sockets=[https_socket])),
                     asyncio.create_task(http.serve(sockets=[http_socket]))]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            https.should_exit = http.should_exit = True
            await asyncio.gather(*tasks)
        finally:
            worker.stop()


def main():
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    settings = Settings()
    if sys.argv[1:] == ["healthcheck"]:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        with urlopen(f"https://127.0.0.1:{settings.https_port}/healthz", context=context, timeout=3) as response:
            return 0 if response.status == 200 else 1
    if sys.argv[1:]:
        raise SystemExit("Unbekannter Befehl.")
    settings.prepare()
    with FileLock(settings.state / "mirror.lock", timeout=0):
        store = Store(settings)
        cert, key = prepare_tls(settings)
        asyncio.run(serve(settings, store, cert, key))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
