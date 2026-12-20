import logging
import os
import time
from pathlib import Path

from .store import Store, TOOL_NAMES
from .tools import coding, system, vision
from .vllm_client import VllmClient


DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
STORE = Store(DATA_DIR)
LOGGER = logging.getLogger("vllm_mcp_manager")


async def execute_tool(name, arguments=None):
    arguments = arguments or {}
    if name not in TOOL_NAMES or not isinstance(arguments, dict):
        raise ValueError("Unbekanntes Werkzeug oder ungueltige Argumente")
    config = STORE.get_config()
    if not config["enabled_tools"].get(name):
        raise ValueError(f"Werkzeug {name} ist deaktiviert")
    client = VllmClient(config["base_url"], os.getenv("VLLM_API_KEY", ""))
    start = time.monotonic()
    try:
        if name in vision.PROMPTS:
            result, tokens = await vision.run(name, arguments, client, config["model"])
        elif name in coding.PROMPTS:
            result, tokens = await coding.run(name, arguments, client, config["model"])
        else:
            result, tokens = await system.run(name, client, config["model"])
    except Exception as exc:
        STORE.record_call(failed=True)
        LOGGER.warning("tool=%s status=error seconds=%.2f error=%s", name, time.monotonic() - start, str(exc)[:300])
        raise
    STORE.record_call(tokens=tokens)
    LOGGER.info("tool=%s status=ok tokens=%d seconds=%.2f", name, tokens, time.monotonic() - start)
    return result

