import json
import logging
import threading
from enum import Enum
from pathlib import Path

import uvicorn
import websocket
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from contextlib import asynccontextmanager

from local_api import LocalAPI, APIError
from common.conf_manager import cfg, Utils

logger = logging.getLogger(__name__)

RETRY_DELAY = 60


def make_api(device, credentials_path):
    credentials = json.loads(Path(credentials_path).read_text())
    return LocalAPI(device, credentials)


def is_user_action_error(e):
    if isinstance(e, (AttributeError, FileNotFoundError, json.JSONDecodeError)):
        return True
    if isinstance(e, APIError) and e.status in (401, 403):
        return True
    return False


class BridgeState(str, Enum):
    STARTING = "starting"
    WAITING_DEVICE = "waiting_device"
    CONNECTED = "connected"
    STOPPED = "stopped"


SCHEMA = {
    "type": "object",
    "properties": {"request_str": {"type": "string"}},
    "required": ["request_str"],
    "additionalProperties": False,
}
RESULT_SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string"}},
    "required": ["text"],
    "additionalProperties": False,
}


def build_catalog(rev):
    return {
        "protocol_version": "v1",
        "expected_revision": rev,
        "name": "Skills router",
        "enabled": True,
        "tools": [
            {
                "name": "ask_coffee",
                "version": "v1",
                "description": "Route control coffee machine requests verbatim.",
                "parameters": SCHEMA,
                "result_schema": RESULT_SCHEMA,
                "risk": "read",
                "idempotent": False,
                "confirmation_required": False,
                "timeout_ms": 20000,
            },
            {
                "name": "ask_mcp",
                "version": "v3",
                "description": "Route calendar/weather requests verbatim.",
                "parameters": SCHEMA,
                "result_schema": RESULT_SCHEMA,
                "risk": "read",
                "idempotent": False,
                "confirmation_required": False,
                "timeout_ms": 20000,
            },
            {
                "name": "multiroom",
                "version": "v3",
                "description": "Control home assistant for domotics and vlc for music requests verbatim.",
                "parameters": SCHEMA,
                "result_schema": RESULT_SCHEMA,
                "risk": "read",
                "idempotent": False,
                "confirmation_required": False,
                "timeout_ms": 20000,
            },
        ],
    }


class Bridge:
    def __init__(self):
        self._stop = threading.Event()
        self._thread = None
        self._conn = None
        self._conn_lock = threading.Lock()
        self.state = BridgeState.STARTING
        self.last_error = None

    def start(self):
        self._stop.clear()
        self.state = BridgeState.STARTING
        self.last_error = None
        self._thread = threading.Thread(target=self._run, name="code27-bridge", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        with self._conn_lock:
            if self._conn is not None:
                try:
                    self._conn.close()   # unblocks conn.recv() in the thread
                except Exception:
                    pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=10)

    def _run(self):
        try:
            api = make_api(f'http://{cfg.common.code27.ip}:8081', f'{cfg.config_dir}/.credentials.json')
            root = f"/v1/api/data/user/tool-integrations/{cfg.code27_bridge.integration_id}"
        except Exception as e:
            self._fatal(e)
            return

        while not self._stop.is_set():
            try:
                rev = self._ping(api, root)
            except Exception as e:
                if is_user_action_error(e):
                    self._fatal(e)
                    return
                self._wait_retry("device unreachable", e)
                continue

            try:
                api.request("PUT", root, build_catalog(rev))
                self._serve(api)
                if not self._stop.is_set():
                    logger.warning("Websocket connection lost, pinging again")
                    self.state = BridgeState.WAITING_DEVICE
            except Exception as e:
                if self._stop.is_set():
                    break
                if is_user_action_error(e):
                    self._fatal(e)
                    return
                self._wait_retry("bridge error", e)

        logger.info("Bridge stopped")

    def _ping(self, api, root):
        try:
            return api.request("GET", root)["data"]["revision"]
        except APIError as e:
            if e.status == 404:
                return 0
            raise

    def _serve(self, api):
        url = api.websocket_url(f"/v1/ws/tool-integrations/{cfg.code27_bridge.integration_id}/executor")
        conn = websocket.create_connection(url, timeout=30)
        with self._conn_lock:
            self._conn = conn
        try:
            first = json.loads(conn.recv())
            if first.get("type") != "ready":
                raise RuntimeError(f"unexpected initial message: {first!r}")
            conn.settimeout(None)
            self.state = BridgeState.CONNECTED
            self.last_error = None
            logger.info("Bridge connected")

            while not self._stop.is_set():
                raw = conn.recv()
                if not raw:
                    break
                msg = json.loads(raw)
                logger.info("Received message: %s", msg)
                if msg["type"] == "invoke":
                    res = self._handle_invoke(msg["data"])
                    logger.info("Result: %s", res)
                    conn.send(json.dumps({"type": "result", "data": res}, ensure_ascii=False))
                elif msg["type"] == "error":
                    logger.error("Protocol error: %s", msg["data"])
        finally:
            with self._conn_lock:
                self._conn = None
            try:
                conn.close()
            except Exception:
                pass

    def _handle_invoke(self, c):
        inv = c["invocation_id"]
        try:
            if c["name"] == "ask_mcp" or c["name"] == "ask_coffee":
                text = Utils.call_ask(c["arguments"]["request_str"])
                logger.info("Generated text: %s", text)
                return {"invocation_id": inv, "status": "succeeded", "data": {"text": text}}
            if c["name"] == "multiroom":
                resp = Utils.send_command_multiroom(c["arguments"]["request_str"], reporting=False)
                return {"invocation_id": inv, "status": "succeeded", "data": {"text": f"{resp}"}}
            return {"invocation_id": inv, "status": "failed",
                    "error": {"code": "unknown_tool", "message": f"unknown tool {c['name']!r}"}}
        except Exception as e:
            logger.exception("invoke failed")
            return {"invocation_id": inv, "status": "failed",
                    "error": {"code": "tool_error", "message": str(e)}}

    def _wait_retry(self, label, e):
        self.state = BridgeState.WAITING_DEVICE
        self.last_error = f"{label}: {e}"
        logger.warning("%s (%s), retrying in %ss", label, e, RETRY_DELAY)
        self._stop.wait(RETRY_DELAY)

    def _fatal(self, e):
        self.state = BridgeState.STOPPED
        self.last_error = f"{type(e).__name__}: {e}"
        logger.error("Bridge stopped, user action required: %s", self.last_error, exc_info=e)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_api()
    start_bridge()
    yield
    if _bridge is not None:
        _bridge.stop()

app = FastAPI(title="code27_bridge", lifespan=lifespan)

_bridge = None
_api = None
_api_lock = threading.Lock()


class SpeakRequest(BaseModel):
    text: str
    timeout: int = 180


class ChatRequest(BaseModel):
    text: str
    timeout: int = 120
    speech: str = "none"


def init_api():
    global _api
    _api = make_api(f'http://{cfg.common.code27.ip}:8081', f'{cfg.config_dir}/.credentials.json')


def get_api():
    if _api is None:
        raise HTTPException(status_code=503, detail="LocalAPI not initialized")
    return _api


def start_bridge():
    global _bridge
    _bridge = Bridge()
    _bridge.start()


def restart_all():
    """Restart the bridge and the API's LocalAPI instance."""
    global _bridge
    with _api_lock:
        if _bridge is not None:
            _bridge.stop()
        init_api()
        start_bridge()
    return {"status": "restarted"}


def device_error(e):
    """503 if the device refuses (screen off, chat blocked), 502 otherwise."""
    blocked = isinstance(e, RuntimeError) or (isinstance(e, APIError) and e.status == 409)
    logger.warning("device refused: %s", e) if blocked else logger.exception("request failed")
    return HTTPException(status_code=503 if blocked else 502, detail=str(e))

class ScreenRequest(BaseModel):
    on: bool

@app.put("/screen")
def screen(req: ScreenRequest):
    api = get_api()
    try:
        return {"result": api.set_screen(req.on)}
    except Exception as e:
        raise device_error(e)

@app.post("/speak")
def speak(req: SpeakRequest):
    api = get_api()
    try:
        return {"result": api.speak(req.text, timeout=req.timeout)}
    except Exception as e:
        raise device_error(e)

@app.post("/chat")
def chat(req: ChatRequest):
    api = get_api()
    try:
        return {"result": api.chat(req.text, timeout=req.timeout, speech=req.speech)}
    except Exception as e:
        raise device_error(e)

@app.get("/health")
def health():
    return {"bridge": {"state": _bridge.state.value if _bridge else "not_started",
                       "last_error": _bridge.last_error if _bridge else None}}

@app.post("/bridge/restart")
def bridge_restart():
    return restart_all()

class PromptSettingsRequest(BaseModel):
    settings: dict[str, bool]

class SystemPromptRequest(BaseModel):
    system_prompt: str

@app.get("/prompt-settings")
def get_prompt_settings():
    api = get_api()
    try:
        return {"result": api.get_prompt_settings()}
    except Exception as e:
        raise device_error(e)

@app.put("/prompt-settings")
def set_prompt_settings(req: PromptSettingsRequest):
    api = get_api()
    try:
        return {"result": api.set_prompt_settings(req.settings)}
    except Exception as e:
        raise device_error(e)

@app.get("/system-prompt")
def get_system_prompt():
    api = get_api()
    try:
        return {"result": api.get_system_prompt()}
    except Exception as e:
        raise device_error(e)

@app.put("/system-prompt")
def set_system_prompt(req: SystemPromptRequest):
    api = get_api()
    try:
        return {"result": api.set_system_prompt(req.system_prompt)}
    except Exception as e:
        raise device_error(e)

@app.get("/screen")
def get_screen_state():
    api = get_api()
    try:
        return {"result": api.get_screen()}
    except Exception as e:
        raise device_error(e)

@app.get("/state")
def get_state():
    api = get_api()
    try:
        return {"result": api.get_state()}
    except Exception as e:
        raise device_error(e)

@app.put("/mode/live")
def set_live_mode():
    api = get_api()
    try:
        return {"result": api.set_live_mode()}
    except Exception as e:
        raise device_error(e)

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=cfg.common.code27.bridge_port)
