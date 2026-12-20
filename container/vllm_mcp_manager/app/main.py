import hmac
import logging
import os
from contextlib import asynccontextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from mcp.server.transport_security import TransportSecuritySettings

from .activity import reset_activity
from .mcp_server import mcp
from .service import DATA_DIR, STORE, execute_tool
from .store import TOOL_GROUPS, normalize_base_url
from .vllm_client import VllmClient


TOKEN = os.getenv("MCP_MANAGER_TOKEN", "")
if len(TOKEN) < 32 or TOKEN.lower().startswith("change"):
    raise RuntimeError("MCP_MANAGER_TOKEN muss ein zufaelliges Token mit mindestens 32 Zeichen sein")

HOSTS = [host.strip() for host in os.getenv("MCP_ALLOWED_HOSTS", "0.0.0.0:16000,localhost:16000,127.0.0.1:16000").split(",") if host.strip()]
if not HOSTS:
    raise RuntimeError("MCP_ALLOWED_HOSTS darf nicht leer sein")
ORIGINS = [f"{scheme}://{host}" for host in HOSTS for scheme in ("http", "https")]
STATIC_DIR = Path(__file__).parent / "static"
INDEX_FILE = Path(__file__).parent / "templates" / "index.html"

DATA_DIR.joinpath("logs").mkdir(parents=True, exist_ok=True)
handler = RotatingFileHandler(DATA_DIR / "logs" / "manager.log", maxBytes=1_000_000, backupCount=3)
handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
logging.getLogger("vllm_mcp_manager").addHandler(handler)
logging.getLogger("vllm_mcp_manager").setLevel(logging.INFO)

mcp_app = mcp.streamable_http_app(
    streamable_http_path="/mcp",
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(allowed_hosts=HOSTS, allowed_origins=ORIGINS),
)


@asynccontextmanager
async def lifespan(_app):
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="vLLM MCP Manager", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


@app.middleware("http")
async def bearer_auth(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/") or path == "/mcp" or path.startswith("/mcp/"):
        authorization = request.headers.get("authorization", "")
        scheme, _, supplied = authorization.partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(supplied, TOKEN):
            return JSONResponse({"detail": "Zugriffstoken fehlt oder ist ungueltig"}, status_code=401)
        try:
            if int(request.headers.get("content-length", "0")) > 4_000_000:
                return JSONResponse({"detail": "Anfrage zu gross"}, status_code=413)
        except ValueError:
            return JSONResponse({"detail": "Ungueltige Content-Length"}, status_code=400)
    return await call_next(request)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/")
async def index():
    return FileResponse(INDEX_FILE)


@app.get("/api/status")
async def status():
    return {"config": STORE.get_config(), "stats": STORE.get_stats(), "groups": TOOL_GROUPS}


@app.post("/api/config")
async def save_config(request: Request):
    try:
        data = await request.json()
        return {"config": STORE.save_config(data)}
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/models")
async def models(request: Request):
    try:
        data = await request.json()
        base_url = normalize_base_url(data.get("base_url") or STORE.get_config()["base_url"])
        client = VllmClient(base_url, os.getenv("VLLM_API_KEY", ""))
        found = await client.models()
        return {"models": [{"id": model["id"]} for model in found], "base_url": base_url}
    except (ValueError, RuntimeError, AttributeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/test")
async def test_tool(request: Request):
    try:
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError("Ungueltige Anfrage")
        result = await execute_tool(data.get("tool", ""), data.get("arguments", {}))
        return {"result": result, "stats": STORE.get_stats()}
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/logs")
async def logs():
    path = DATA_DIR / "logs" / "manager.log"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-50:]
    except FileNotFoundError:
        lines = []
    return {"lines": lines}


@app.post("/api/stats/reset")
async def reset_stats():
    return {"stats": STORE.reset_stats()}


@app.post("/api/logs/reset")
async def reset_logs():
    reset_activity(handler)
    return {"lines": []}


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.mount("/", mcp_app)

