"""实时天气查询工具（Open-Meteo，无需 API Key）。

只查询当前实况，不做预报；返回可直接朗读的中文摘要。
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

log = logging.getLogger("qwen-voice.weather")

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
TIMEOUT_SECONDS = 6.0

WEATHER_CODES: dict[int, str] = {
    0: "晴",
    1: "大部晴朗",
    2: "多云",
    3: "阴",
    45: "有雾",
    48: "雾凇",
    51: "小毛毛雨",
    53: "毛毛雨",
    55: "大毛毛雨",
    56: "冻毛毛雨",
    57: "强冻毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    66: "冻雨",
    67: "强冻雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    77: "米雪",
    80: "小阵雨",
    81: "阵雨",
    82: "强阵雨",
    85: "小阵雪",
    86: "强阵雪",
    95: "雷暴",
    96: "雷暴伴小冰雹",
    99: "雷暴伴强冰雹",
}

WIND_DIRECTIONS = ["北", "东北", "东", "东南", "南", "西南", "西", "西北"]


class CityNotFound(Exception):
    """城市无法解析。"""


def _get_json(url: str) -> dict[str, Any]:
    request = Request(url, headers={"User-Agent": "tianxiaotian-weather/1.0"})
    with urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310 - 固定可信域名
        return json.loads(response.read().decode("utf-8"))


def _wind_direction(degrees: float | None) -> str:
    if degrees is None:
        return "未知"
    index = int(((degrees % 360) + 22.5) // 45) % 8
    return WIND_DIRECTIONS[index]


def _wind_scale(kmh: float | None) -> int:
    if kmh is None:
        return 0
    thresholds = [1, 6, 12, 20, 29, 39, 50, 62, 75, 89, 103, 118]
    for scale, limit in enumerate(thresholds):
        if kmh < limit:
            return scale
    return 12


def _fire_risk(humidity: float, wind_kmh: float, precipitation: float) -> str:
    if precipitation > 0.1:
        return "低"
    if humidity <= 30 and wind_kmh >= 20:
        return "高"
    if humidity <= 50 and wind_kmh >= 10:
        return "中"
    return "低"


def _display_name(result: dict[str, Any]) -> str:
    name = str(result.get("name") or "")
    admin = str(result.get("admin1") or "")
    if admin and name and name not in admin and admin not in name:
        return f"{admin}{name}"
    return name


def _fetch_weather(city: str, region: str | None) -> dict[str, Any]:
    query = urlencode({"name": city, "count": 5, "language": "zh", "format": "json"})
    geo = _get_json(f"{GEOCODE_URL}?{query}")
    results = geo.get("results") or []
    if not results:
        raise CityNotFound(f"没有找到“{city}”的天气数据，请告诉我城市名，或加上省份再试。")

    place = results[0]
    if region:
        region_lower = region.lower()

        def matches(item: dict[str, Any]) -> bool:
            fields = ("admin1", "admin2", "name", "country")
            haystack = " ".join(str(item.get(key) or "") for key in fields).lower()
            return region_lower in haystack

        matched = [item for item in results if matches(item)]
        if not matched:
            raise CityNotFound(f"没有找到{region}的{city}，请确认城市和省份名称。")
        place = matched[0]

    latitude = place["latitude"]
    longitude = place["longitude"]
    forecast_query = urlencode(
        {
            "latitude": latitude,
            "longitude": longitude,
            "current": ",".join(
                [
                    "temperature_2m",
                    "relative_humidity_2m",
                    "apparent_temperature",
                    "precipitation",
                    "weather_code",
                    "wind_speed_10m",
                    "wind_direction_10m",
                    "wind_gusts_10m",
                ]
            ),
            "timezone": "auto",
            "forecast_days": 1,
        }
    )
    forecast = _get_json(f"{FORECAST_URL}?{forecast_query}")
    current = forecast.get("current") or {}

    temperature = float(current.get("temperature_2m") or 0)
    feels_like = float(current.get("apparent_temperature") or temperature)
    humidity = float(current.get("relative_humidity_2m") or 0)
    precipitation = float(current.get("precipitation") or 0)
    wind_speed = float(current.get("wind_speed_10m") or 0)
    wind_gusts = float(current.get("wind_gusts_10m") or 0)
    wind_degrees = current.get("wind_direction_10m")
    code = int(current.get("weather_code") or 0)
    description = WEATHER_CODES.get(code, "未知天气")
    direction = _wind_direction(wind_degrees)
    scale = _wind_scale(wind_speed)
    risk = _fire_risk(humidity, wind_speed, precipitation)

    pieces = [
        f"{_display_name(place)}现在{description}",
        f"气温 {temperature:.0f} 摄氏度",
        f"体感 {feels_like:.0f} 度",
        f"湿度 {humidity:.0f}%",
        f"{direction}风 {scale} 级",
    ]
    if precipitation > 0:
        pieces.insert(2, f"降水 {precipitation:.1f} 毫米")
    speak = "，".join(pieces) + "。"
    if risk == "高":
        speak += "户外火险参考：高，请避免野外用火。"
    elif risk == "中":
        speak += "户外火险参考：中。"
    if len(speak) > 180:
        speak = speak[:178] + "。"

    return {
        "ok": True,
        "speak": speak,
        "city": _display_name(place),
        "country": place.get("country"),
        "admin": place.get("admin1"),
        "temperature_c": round(temperature, 1),
        "feels_like_c": round(feels_like, 1),
        "humidity_percent": round(humidity, 1),
        "weather": description,
        "wind_direction": direction,
        "wind_scale": scale,
        "wind_speed_kmh": round(wind_speed, 1),
        "wind_gusts_kmh": round(wind_gusts, 1),
        "precipitation_mm": round(precipitation, 2),
        "fire_risk": risk,
        "fire_risk_note": "依据湿度、风速和降水估算，仅供户外用火参考。",
        "observed_at": current.get("time"),
        "timezone": forecast.get("timezone"),
        "source": "Open-Meteo",
    }


async def query_weather(city: str, region: str | None = None) -> dict[str, Any]:
    """查询城市当前实况，返回统一工具结果。"""
    try:
        return await asyncio.to_thread(_fetch_weather, city, region)
    except CityNotFound as exc:
        return {"ok": False, "error": "city_not_found", "speak": str(exc)}
    except (HTTPError, URLError, TimeoutError) as exc:
        log.warning("天气服务请求失败: %s", type(exc).__name__)
        return {"ok": False, "error": "weather_unavailable", "speak": "实时天气服务暂时不可用，请稍后再试。"}
    except Exception:  # noqa: BLE001
        log.exception("天气查询异常")
        return {"ok": False, "error": "weather_failed", "speak": "实时天气查询失败，请稍后再试。"}
