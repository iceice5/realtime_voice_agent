"""在 WebSocket 代理中拦截 Function Call，执行工具并回填结果。"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from server.tool_runner import run_tool

log = logging.getLogger("qwen-voice.tool-bridge")

TOOL_RESULT_TIMEOUT_SECONDS = 6.5
COLLECT_WINDOW_SECONDS = 0.25

_FALLBACK = {
    "ok": False,
    "error": "tool_failed",
    "speak": "查询失败了，请稍后再试，或直接拨打 119 咨询。",
}


class ToolBridge:
    """每个 WebSocket 连接一个实例，负责收集调用、执行工具、回填结果。"""

    def __init__(self, client: Any, upstream: Any) -> None:
        self.client = client
        self.upstream = upstream
        self._calls: dict[str, dict[str, Any]] = {}
        self._timer: asyncio.Task[None] | None = None
        self._flush_task: asyncio.Task[None] | None = None
        self._active: set[asyncio.Task[Any]] = set()
        self._generation = 0
        self._closed = False
        self._lock = asyncio.Lock()

    async def handle_server_event(self, event: dict[str, Any]) -> None:
        event_type = event.get("type")

        if event_type == "response.function_call_arguments.done":
            self._collect(event)
        elif event_type == "response.output_item.done":
            item = event.get("item") or {}
            if item.get("type") == "function_call":
                self._collect(item)
        elif event_type == "response.done":
            self._cancel_timer()
            self._start_flush()
        elif event_type == "input_audio_buffer.speech_started":
            self.cancel()

    def _collect(self, event: dict[str, Any]) -> None:
        call_id = event.get("call_id")
        name = event.get("name")
        if not isinstance(call_id, str) or not call_id or not isinstance(name, str) or not name:
            return
        if call_id in self._calls:
            return

        self._calls[call_id] = {
            "call_id": call_id,
            "name": name,
            "arguments": event.get("arguments") or "{}",
        }
        log.info("收到工具调用: %s call_id=%s", name, call_id)

        self._cancel_timer()
        generation = self._generation
        self._timer = asyncio.create_task(self._flush_later(generation))

    async def _flush_later(self, generation: int) -> None:
        try:
            await asyncio.sleep(COLLECT_WINDOW_SECONDS)
        except asyncio.CancelledError:
            return
        if generation != self._generation or self._closed:
            return
        self._start_flush()

    def _cancel_timer(self) -> None:
        if self._timer and not self._timer.done():
            self._timer.cancel()
        self._timer = None

    def _start_flush(self) -> None:
        if self._closed:
            return
        if self._flush_task and not self._flush_task.done():
            return
        self._flush_task = asyncio.create_task(self._flush())

    async def _flush(self) -> None:
        async with self._lock:
            if self._closed or not self._calls:
                return
            generation = self._generation
            calls = list(self._calls.values())
            self._calls.clear()

        for call in calls:
            await self._notify(
                "proxy.tool.started",
                name=call["name"],
                call_id=call["call_id"],
            )

        tasks = [asyncio.create_task(self._execute(call)) for call in calls]
        self._active.update(tasks)
        try:
            results = await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            self._active.difference_update(tasks)

        if generation != self._generation or self._closed:
            return

        for call, outcome in zip(calls, results):
            if isinstance(outcome, Exception):
                result, elapsed_ms = _FALLBACK, 0
            else:
                result, elapsed_ms = outcome

            output = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
            await self._send_upstream(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "function_call_output",
                        "call_id": call["call_id"],
                        "output": output,
                    },
                }
            )
            log.info(
                "工具完成: %s call_id=%s ok=%s elapsed=%dms",
                call["name"],
                call["call_id"],
                result.get("ok"),
                elapsed_ms,
            )
            await self._notify(
                "proxy.tool.finished",
                name=call["name"],
                call_id=call["call_id"],
                ok=bool(result.get("ok")),
                elapsed_ms=elapsed_ms,
            )

        await self._send_upstream({"type": "response.create"})

    async def _execute(self, call: dict[str, Any]) -> tuple[dict[str, Any], int]:
        start = time.monotonic()
        try:
            arguments = json.loads(call["arguments"])
            if not isinstance(arguments, dict):
                raise ValueError("arguments must be an object")
        except (json.JSONDecodeError, ValueError):
            return {
                "ok": False,
                "error": "invalid_arguments",
                "speak": "我没有理解查询条件，请再说一次城市名。",
            }, 0

        try:
            result = await asyncio.wait_for(
                run_tool(call["name"], arguments),
                timeout=TOOL_RESULT_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            result = {
                "ok": False,
                "error": "timeout",
                "speak": "查询超时了，请稍后再试。",
            }
        except Exception:  # noqa: BLE001
            log.exception("工具执行异常")
            result = _FALLBACK

        return result, int((time.monotonic() - start) * 1000)

    async def _send_upstream(self, payload: dict[str, Any]) -> None:
        try:
            await self.upstream.send(json.dumps(payload, ensure_ascii=False))
        except Exception as exc:  # noqa: BLE001
            log.info("发送工具结果失败: %s", type(exc).__name__)

    async def _notify(self, event_type: str, **fields: Any) -> None:
        if self._closed:
            return
        try:
            await self.client.send_text(
                json.dumps({"type": event_type, **fields}, ensure_ascii=False)
            )
        except Exception:  # noqa: BLE001
            pass

    def cancel(self) -> None:
        self._generation += 1
        self._calls.clear()
        self._cancel_timer()
        if self._flush_task and not self._flush_task.done():
            self._flush_task.cancel()
        for task in list(self._active):
            task.cancel()

    def close(self) -> None:
        self._closed = True
        self.cancel()
