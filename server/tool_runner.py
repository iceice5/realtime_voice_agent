"""Function Call 工具注册、参数校验与执行。"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable

from server.weather import query_weather

log = logging.getLogger("qwen-voice.tools")

TOOL_TIMEOUT_SECONDS = 6.0

WEATHER_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "get_realtime_weather",
        "description": (
            "查询指定城市当前的实时天气，包括天气现象、气温、体感温度、湿度、风向风速和降水，"
            "并给出户外火险参考。用户问“现在天气”“实时天气”“外面冷不冷”“有没有下雨”时调用。"
            "只查当前实况，不提供未来天气预报。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "city": {
                    "type": "string",
                    "maxLength": 40,
                    "description": "城市名，例如北京、杭州、成都。",
                },
                "region": {
                    "type": "string",
                    "maxLength": 40,
                    "description": "省、州或地区，用于区分同名城市，可选。",
                },
            },
            "required": ["city"],
        },
    },
}

# 只有已实现的工具才会注入会话，避免模型调用未实现的空壳。
TOOL_DEFINITIONS: list[dict[str, Any]] = [WEATHER_TOOL]


async def _weather_handler(arguments: dict[str, Any]) -> dict[str, Any]:
    city = arguments.get("city")
    region = arguments.get("region")

    if not isinstance(city, str) or not city.strip():
        return {
            "ok": False,
            "error": "invalid_arguments",
            "speak": "请告诉我具体的城市名，我再帮你查实时天气。",
        }
    if len(city.strip()) > 40:
        return {"ok": False, "error": "invalid_arguments", "speak": "城市名太长了，请只说城市名称。"}
    if region is not None and not isinstance(region, str):
        region = None

    return await query_weather(city.strip(), region.strip() if region else None)


_HANDLERS: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]] = {
    "get_realtime_weather": _weather_handler,
}


async def run_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """执行工具，永远返回可朗读的结构，不向模型抛异常。"""
    handler = _HANDLERS.get(name)
    if handler is None:
        log.warning("未知工具: %s", name)
        return {
            "ok": False,
            "error": "unknown_tool",
            "speak": "这个功能暂时不可用，请换一种问法，或直接拨打 119 咨询。",
        }

    if not isinstance(arguments, dict):
        return {
            "ok": False,
            "error": "invalid_arguments",
            "speak": "我没有理解查询条件，请再说一次城市名。",
        }

    try:
        result = await asyncio.wait_for(handler(arguments), timeout=TOOL_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        log.warning("工具超时: %s", name)
        return {
            "ok": False,
            "error": "timeout",
            "speak": "查询超时了，请稍后再试。",
        }
    except Exception:  # noqa: BLE001
        log.exception("工具执行失败: %s", name)
        return {
            "ok": False,
            "error": "tool_failed",
            "speak": "查询失败了，请稍后再试。",
        }

    if not isinstance(result, dict):
        return {
            "ok": False,
            "error": "invalid_result",
            "speak": "查询结果异常，请稍后再试。",
        }

    result.setdefault("ok", True)
    return result
