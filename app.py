"""Qwen 实时语音助手后端。

浏览器 <-> 本服务(WebSocket 代理) <-> 阿里百炼 Realtime API
API Key 只保存在服务端，不会暴露给浏览器。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from urllib.parse import quote

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.websockets import WebSocketState
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from server.tool_bridge import ToolBridge
from server.tool_runner import TOOL_DEFINITIONS

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

MODEL = os.getenv("QWEN_MODEL", "qwen-audio-3.1-realtime-flash")
VOICE = os.getenv("QWEN_VOICE", "longanfengyue_v3.1")
WS_BASE = os.getenv(
    "DASHSCOPE_WS_URL", "wss://dashscope.aliyuncs.com/api-ws/v1/realtime"
).rstrip("/")
API_KEY = os.getenv("DASHSCOPE_API_KEY", "").strip()
PORT = int(os.getenv("PORT", "8000"))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("qwen-voice")

app = FastAPI(title="Qwen Realtime Voice Assistant", docs_url=None, redoc_url=None)


@app.get("/api/config")
async def config() -> JSONResponse:
    return JSONResponse(
        {"model": MODEL, "voice": VOICE, "ready": bool(API_KEY)},
        headers={"Cache-Control": "no-store"},
    )


@app.websocket("/ws")
async def ws_proxy(client: WebSocket) -> None:
    await client.accept()

    if not API_KEY:
        log.error("未配置 DASHSCOPE_API_KEY")
        await _safe_close(client, 1011, "DASHSCOPE_API_KEY is not configured")
        return

    url = f"{WS_BASE}?model={quote(MODEL)}"
    log.info("连接百炼: %s", url)

    try:
        async with connect(
            url,
            additional_headers={
                "Authorization": f"Bearer {API_KEY}",
                "x-dashscope-dataInspection": "disable",
            },
            open_timeout=15,
            ping_interval=20,
            ping_timeout=20,
            max_size=None,
        ) as upstream:
            await _relay(client, upstream)
    except ConnectionClosed as exc:
        log.info("百炼连接已关闭: %s", exc)
        await _safe_close(client, 1011, "upstream closed")
    except Exception as exc:  # noqa: BLE001
        log.exception("代理异常: %s", exc)
        await _safe_close(client, 1011, "upstream error")


async def _relay(client: WebSocket, upstream: ClientConnection) -> None:
    """双向转发，任意一侧结束时关闭另一侧。"""
    bridge = ToolBridge(client, upstream)
    upstream_task = asyncio.create_task(_pump_client_to_upstream(client, upstream))
    downstream_task = asyncio.create_task(
        _pump_upstream_to_client(upstream, client, bridge)
    )

    try:
        done, pending = await asyncio.wait(
            {upstream_task, downstream_task}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

        for task in done:
            exc = task.exception()
            if exc:
                log.info("转发任务结束: %s", exc)
    finally:
        bridge.close()

    await _safe_close(client, 1000, "closed")


async def _pump_client_to_upstream(
    client: WebSocket, upstream: ClientConnection
) -> None:
    while True:
        message = await client.receive()
        if message["type"] == "websocket.disconnect":
            raise ConnectionClosed(None, None)

        text = message.get("text")
        data = message.get("bytes")
        if text is not None:
            await upstream.send(_inject_tools(text))
        elif data is not None:
            await upstream.send(data)


async def _pump_upstream_to_client(
    upstream: ClientConnection, client: WebSocket, bridge: ToolBridge
) -> None:
    async for message in upstream:
        if isinstance(message, str):
            try:
                event = json.loads(message)
            except json.JSONDecodeError:
                event = None
            if event is not None:
                await bridge.handle_server_event(event)
            _log_event(message)
            await client.send_text(message)
        else:
            await client.send_bytes(message)


def _inject_tools(text: str) -> str:
    """在 session.update 中强制注入服务端实现的工具。"""
    try:
        event = json.loads(text)
    except json.JSONDecodeError:
        return text

    if event.get("type") != "session.update":
        return text
    session = event.get("session")
    if not isinstance(session, dict):
        return text

    session["tools"] = TOOL_DEFINITIONS
    session.pop("enable_search", None)
    return json.dumps(event, ensure_ascii=False)


def _log_event(message: str | bytes) -> None:
    if isinstance(message, str) and len(message) <= 512:
        try:
            event = json.loads(message)
        except json.JSONDecodeError:
            return
        event_type = event.get("type", "?")
        log.info("qwen <- %s", event_type)
        if event_type == "error":
            log.error("qwen error: %s", event.get("error"))


async def _safe_close(client: WebSocket, code: int, reason: str) -> None:
    if client.client_state != WebSocketState.CONNECTED:
        return
    try:
        await client.close(code=code, reason=reason)
    except Exception:  # noqa: BLE001 - 对端可能已断开
        pass


app.mount("/", StaticFiles(directory=BASE_DIR / "public", html=True), name="static")


if __name__ == "__main__":
    if not API_KEY:
        log.warning("未检测到 DASHSCOPE_API_KEY，请先复制 .env.example 为 .env")
    log.info("模型: %s", MODEL)
    log.info("地址: http://localhost:%s", PORT)
    uvicorn.run(app, host="127.0.0.1", port=PORT)
