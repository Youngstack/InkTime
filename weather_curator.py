#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
InkTime 懂天气选片引擎（Weather-Aware Photo Curation）：
- 免 Key 获取实时天气（Open-Meteo 全球开放接口，内置常见中文城市坐标表 + 自动地理编码 + 本地缓存）
- 双层选片架构：
  1. 本地零成本语义氛围打分（利用 photos.db 已有的 caption / side_caption / type / 季节 / 回忆分 / 美观分）
  2. 可选 Gemini AI 策展微调（复用 config.py 现有 API_CHANNELS 免费视觉/文本通道，挑出最应景的一组并生成温暖导语）
- 任何网络或接口异常均自动降级，绝不阻塞凌晨定时渲染
"""

from __future__ import annotations

import datetime as dt
import json
import os
import random
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import requests


# 常见中文城市内置坐标表（免去额外地理编码请求，离线也能保留名称）
BUILTIN_CITY_COORDS: Dict[str, Tuple[float, float, str]] = {
    "上海": (31.2304, 121.4737, "上海"),
    "北京": (39.9042, 116.4074, "北京"),
    "广州": (23.1291, 113.2644, "广州"),
    "深圳": (22.5431, 114.0579, "深圳"),
    "杭州": (30.2741, 120.1551, "杭州"),
    "南京": (32.0603, 118.7969, "南京"),
    "苏州": (31.2989, 120.5853, "苏州"),
    "成都": (30.5728, 104.0668, "成都"),
    "重庆": (29.5630, 106.5516, "重庆"),
    "武汉": (30.5928, 114.3055, "武汉"),
    "西安": (34.3416, 108.9398, "西安"),
    "长沙": (28.2282, 112.9388, "长沙"),
    "天津": (39.3434, 117.3616, "天津"),
    "青岛": (36.0671, 120.3826, "青岛"),
    "厦门": (24.4798, 118.0894, "厦门"),
    "宁波": (29.8683, 121.5440, "宁波"),
    "无锡": (31.4912, 120.3119, "无锡"),
    "福州": (26.0745, 119.2965, "福州"),
    "郑州": (34.7466, 113.6253, "郑州"),
    "合肥": (31.8206, 117.2272, "合肥"),
    "济南": (36.6512, 117.1201, "济南"),
    "昆明": (25.0389, 102.7183, "昆明"),
    "大理": (25.6065, 100.2676, "大理"),
    "沈阳": (41.8057, 123.4315, "沈阳"),
    "大连": (38.9140, 121.6147, "大连"),
    "哈尔滨": (45.8038, 126.5350, "哈尔滨"),
    "长春": (43.8171, 125.3235, "长春"),
    "珠海": (22.2710, 113.5767, "珠海"),
    "佛山": (23.0215, 113.1214, "佛山"),
    "东莞": (23.0207, 113.7518, "东莞"),
    "香港": (22.3193, 114.1694, "香港"),
    "澳门": (22.1987, 113.5439, "澳门"),
    "台北": (25.0330, 121.5654, "台北"),
    "东京": (35.6762, 139.6503, "东京"),
    "大阪": (34.6937, 135.5023, "大阪"),
    "首尔": (37.5665, 126.9780, "首尔"),
    "济州": (33.4996, 126.5312, "济州"),
    "新加坡": (1.3521, 103.8198, "新加坡"),
}


# WMO 天气代码 -> (中文简称, 氛围标签)
def decode_wmo_code(code: Optional[int]) -> Tuple[str, str]:
    if code is None:
        return "多云", "cloudy"
    c = int(code)
    if c == 0:
        return "晴", "sunny"
    if c == 1:
        return "晴间多云", "sunny"
    if c == 2:
        return "多云", "cloudy"
    if c == 3:
        return "阴", "cloudy"
    if c in (45, 48):
        return "雾", "foggy"
    if c in (51, 53, 55, 56, 57):
        return "细雨", "rainy"
    if c in (61, 80):
        return "小雨", "rainy"
    if c in (63, 81):
        return "中雨", "rainy"
    if c in (65, 66, 67, 82):
        return "大雨", "rainy"
    if c in (71, 73, 75, 77, 85, 86):
        return "雪", "snowy"
    if c in (95, 96, 99):
        return "雷阵雨", "rainy"
    return "多云", "cloudy"


def month_to_season(month: int) -> str:
    if month in (3, 4, 5):
        return "spring"
    if month in (6, 7, 8):
        return "summer"
    if month in (9, 10, 11):
        return "autumn"
    return "winter"


SEASON_ZH: Dict[str, str] = {
    "spring": "春日",
    "summer": "夏日",
    "autumn": "秋日",
    "winter": "冬日",
}

MOOD_THEME_LABEL: Dict[str, str] = {
    "sunny": "阳光明媚 · 户外风景与鲜花",
    "cloudy": "柔和静谧 · 漫步建筑与日常",
    "rainy": "雨日惬意 · 室内展馆与温暖光影",
    "foggy": "朦胧诗意 · 山林远景与安静角落",
    "snowy": "冬雪意境 · 洁白景致与温暖室内",
}

# 各天气氛围对应的中文视觉/文案共鸣词库（词 -> 权重）
MOOD_KEYWORDS: Dict[str, Dict[str, float]] = {
    "sunny": {
        "阳光": 4.5, "蓝天": 4.5, "白云": 3.5, "晴": 4.0, "花": 3.5,
        "盛开": 3.5, "海": 4.0, "海边": 4.5, "草地": 3.0, "公园": 2.5,
        "树": 2.0, "户外": 3.0, "明媚": 4.0, "春日": 3.5, "清新": 2.5,
        "光影": 2.5, "风景": 2.5, "旅行": 2.5, "山": 2.5, "绿": 2.0,
        "湛蓝": 4.0, "蔚蓝": 4.0, "海面": 3.5, "海岸": 3.5,
    },
    "cloudy": {
        "柔和": 3.5, "宁静": 3.5, "清新": 2.5, "淡雅": 3.5, "漫步": 3.5,
        "建筑": 3.0, "街": 3.0, "城市": 2.5, "林": 2.5, "日常": 2.5,
        "安静": 3.5, "文艺": 3.5, "小路": 3.0, "斑驳": 2.5, "树影": 2.5,
        "阴": 3.5, "云": 3.0, "港": 2.5, "风景": 2.0,
    },
    "rainy": {
        "雨": 6.0, "伞": 5.0, "倒影": 4.0, "室内": 4.5, "博物馆": 5.0,
        "展馆": 5.0, "展览": 4.5, "展": 3.5, "手办": 4.0, "文物": 4.5,
        "展柜": 4.5, "咖啡": 4.5, "书": 3.5, "灯": 3.5, "暖光": 4.5,
        "温暖": 4.0, "夜": 3.0, "窗": 3.5, "静谧": 3.0, "玻璃": 2.5,
        "复古": 3.0, "美食": 3.5, "餐": 3.0, "茶": 3.5, "室": 2.5,
    },
    "foggy": {
        "雾": 6.0, "朦胧": 5.0, "虚化": 2.5, "幽暗": 3.0, "树林": 3.5,
        "静谧": 4.0, "诗意": 4.0, "远山": 4.5, "山": 3.0, "水墨": 4.5,
        "宁静": 3.5, "晨": 3.5, "薄雾": 5.5, "柔和": 2.5,
    },
    "snowy": {
        "雪": 6.5, "无声雪": 5.0, "白": 2.5, "洁白": 3.5, "冬": 4.5,
        "室内": 4.0, "暖光": 4.5, "温暖": 4.5, "灯": 3.5, "美食": 3.5,
        "咖啡": 4.0, "博物馆": 3.5, "展览": 3.0, "夕阳": 3.5, "落日": 3.5,
    },
}

TEMP_MODIFIER_KEYWORDS: Dict[str, Dict[str, float]] = {
    "cold": {
        "温暖": 3.5, "暖光": 3.5, "暖": 2.5, "室内": 3.0, "夕阳": 3.0,
        "落日": 3.0, "美食": 3.0, "咖啡": 3.0, "红": 2.0, "灯": 2.5,
        "博物馆": 2.5, "展览": 2.5, "手办": 2.0,
    },
    "hot": {
        "海": 3.5, "海边": 3.5, "水": 2.5, "树荫": 3.5, "绿意": 3.0,
        "清新": 3.0, "夜": 3.0, "室内": 2.5, "蓝色": 2.5, "风": 2.5,
    },
}

SEASON_KEYWORDS: Dict[str, Dict[str, float]] = {
    "spring": {"春": 4.0, "花": 3.0, "樱": 4.0, "紫": 2.0, "生机": 3.0, "嫩绿": 3.0},
    "summer": {"夏": 4.0, "海": 3.0, "蓝天": 2.5, "绿": 2.0, "阳光": 2.5, "蝉": 3.5},
    "autumn": {"秋": 4.5, "银杏": 4.5, "枫": 4.5, "金黄": 3.5, "落叶": 4.0, "夕阳": 2.5},
    "winter": {"冬": 4.5, "雪": 4.0, "暖": 2.5, "室内": 2.5, "灯": 2.0, "展": 2.0},
}


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _normalize_city_key(city: str) -> str:
    s = str(city or "").strip()
    if s.endswith("市") and len(s) >= 3:
        s = s[:-1]
    return s


def resolve_city_coordinates(
    city: str,
    cache_path: Optional[Path] = None,
    timeout: float = 8.0,
) -> Optional[Tuple[float, float, str]]:
    """
    将城市名（如 "上海" / "Shanghai" / "31.23,121.47"）解析为 (lat, lon, display_name)。
    优先命中内置中文城市表和本地缓存，再调用 Open-Meteo 免费 Geocoding 接口。
    """
    raw = str(city or "").strip()
    if not raw:
        return None

    # 支持直接输入 "lat,lon"
    m_coord = re.match(r"^\s*(-?\d+(?:\.\d+)?)\s*[,，]\s*(-?\d+(?:\.\d+)?)\s*$", raw)
    if m_coord:
        lat, lon = float(m_coord.group(1)), float(m_coord.group(2))
        if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
            return lat, lon, f"{lat:.2f},{lon:.2f}"

    key = _normalize_city_key(raw)
    if key in BUILTIN_CITY_COORDS:
        return BUILTIN_CITY_COORDS[key]

    geo_cache: Dict[str, Any] = {}
    if cache_path and cache_path.is_file():
        try:
            loaded = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                geo_cache = loaded
        except Exception:
            geo_cache = {}

    cached_entry = geo_cache.get("geo", {}).get(key)
    if isinstance(cached_entry, dict) and "lat" in cached_entry and "lon" in cached_entry:
        return float(cached_entry["lat"]), float(cached_entry["lon"]), str(cached_entry.get("name") or key)

    try:
        resp = requests.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": key, "count": 1, "language": "zh", "format": "json"},
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        results = data.get("results") or []
        if not results:
            return None
        first = results[0]
        lat = float(first["latitude"])
        lon = float(first["longitude"])
        name = str(first.get("name") or key)
        if cache_path:
            geo_map = geo_cache.get("geo") if isinstance(geo_cache.get("geo"), dict) else {}
            geo_map[key] = {"lat": lat, "lon": lon, "name": name}
            geo_cache["geo"] = geo_map
            try:
                _atomic_write_json(cache_path, geo_cache)
            except Exception:
                pass
        return lat, lon, name
    except Exception:
        return None


def build_weather_badge(weather: Optional[Dict[str, Any]]) -> str:
    """生成适合 800×480 E6 底部栏显示的极简纯文字天气标签（不含彩色 emoji）。"""
    if not isinstance(weather, dict) or not weather.get("condition"):
        return ""
    city = str(weather.get("city") or "").strip()
    cond = str(weather.get("condition") or "").strip()
    t_min = weather.get("temp_min")
    t_max = weather.get("temp_max")
    t_cur = weather.get("temp_current")

    temp_str = ""
    if t_min is not None and t_max is not None:
        try:
            temp_str = f"{int(round(float(t_min)))}~{int(round(float(t_max)))}°C"
        except Exception:
            temp_str = ""
    elif t_cur is not None:
        try:
            temp_str = f"{int(round(float(t_cur)))}°C"
        except Exception:
            temp_str = ""

    parts = [p for p in (city, cond, temp_str) if p]
    return " ".join(parts)


def fetch_weather_snapshot(
    city: str,
    cache_path: Optional[Path] = None,
    ttl_sec: int = 10800,
    force_refresh: bool = False,
    timeout: float = 8.0,
    today: Optional[dt.date] = None,
) -> Optional[Dict[str, Any]]:
    """
    获取指定城市的当日实时天气画像，并带本地缓存与容错降级。
    返回结构：
    {
        "city": "上海",
        "lat": 31.2304, "lon": 121.4737,
        "date": "2026-12-17",
        "weather_code": 61,
        "condition": "小雨",
        "mood": "rainy",
        "temp_current": 10.5, "temp_min": 8.0, "temp_max": 13.0,
        "temp_feel": "cold" | "mild" | "hot",
        "precip_prob": 75,
        "season": "winter",
        "season_zh": "冬日",
        "is_weekend": False,
        "badge": "上海 小雨 8~13°C",
        "theme_label": "雨日惬意 · 室内展馆与温暖光影",
        "fetched_at": "...",
        "from_cache": False,
    }
    """
    city_clean = _normalize_city_key(city)
    if not city_clean:
        return None

    target_date = today or dt.date.today()
    today_iso = target_date.isoformat()

    cache_doc: Dict[str, Any] = {}
    if cache_path and cache_path.is_file():
        try:
            loaded = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cache_doc = loaded
        except Exception:
            cache_doc = {}

    cached_by_city = cache_doc.get("weather") if isinstance(cache_doc.get("weather"), dict) else {}
    cached_item = cached_by_city.get(city_clean)
    now_ts = time.time()
    if (
        not force_refresh
        and isinstance(cached_item, dict)
        and cached_item.get("date") == today_iso
        and (now_ts - float(cached_item.get("fetched_ts") or 0.0)) < ttl_sec
    ):
        out = dict(cached_item)
        out["from_cache"] = True
        return out

    coords = resolve_city_coordinates(city_clean, cache_path=cache_path, timeout=timeout)
    if not coords:
        if isinstance(cached_item, dict) and cached_item.get("date") == today_iso:
            out = dict(cached_item)
            out["from_cache"] = True
            return out
        return None

    lat, lon, display_name = coords
    try:
        resp = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lat,
                "longitude": lon,
                "current": "temperature_2m,weather_code,wind_speed_10m",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                "timezone": "auto",
                "forecast_days": 1,
            },
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        if isinstance(cached_item, dict) and cached_item.get("date") == today_iso:
            out = dict(cached_item)
            out["from_cache"] = True
            out["stale"] = True
            return out
        return None

    cur = data.get("current") or {}
    daily = data.get("daily") or {}

    def _first_val(arr: Any) -> Any:
        if isinstance(arr, list) and arr:
            return arr[0]
        return None

    cur_code = cur.get("weather_code")
    day_code = _first_val(daily.get("weather_code"))
    # 若当天有降水/雪，优先以日级主要天气为准；否则用实时天气
    cur_cond, cur_mood = decode_wmo_code(cur_code)
    day_cond, day_mood = decode_wmo_code(day_code)
    if cur_mood in ("rainy", "snowy", "foggy"):
        w_code, condition, mood = cur_code, cur_cond, cur_mood
    elif day_mood in ("rainy", "snowy"):
        w_code, condition, mood = day_code, day_cond, day_mood
    else:
        w_code = cur_code if cur_code is not None else day_code
        condition, mood = (cur_cond, cur_mood) if cur_code is not None else (day_cond, day_mood)

    temp_cur = cur.get("temperature_2m")
    temp_min = _first_val(daily.get("temperature_2m_min"))
    temp_max = _first_val(daily.get("temperature_2m_max"))
    precip_prob = _first_val(daily.get("precipitation_probability_max"))

    # 判断体感冷热
    temp_feel = "mild"
    try:
        ref_max = float(temp_max) if temp_max is not None else (float(temp_cur) if temp_cur is not None else 20.0)
        ref_cur = float(temp_cur) if temp_cur is not None else ref_max
        if ref_max <= 11.0 or ref_cur <= 8.0:
            temp_feel = "cold"
        elif ref_max >= 31.0 or ref_cur >= 30.0:
            temp_feel = "hot"
    except Exception:
        temp_feel = "mild"

    season = month_to_season(target_date.month)
    snap: Dict[str, Any] = {
        "city": display_name,
        "lat": lat,
        "lon": lon,
        "date": today_iso,
        "weather_code": int(w_code) if w_code is not None else None,
        "condition": condition,
        "mood": mood,
        "temp_current": float(temp_cur) if temp_cur is not None else None,
        "temp_min": float(temp_min) if temp_min is not None else None,
        "temp_max": float(temp_max) if temp_max is not None else None,
        "temp_feel": temp_feel,
        "precip_prob": int(precip_prob) if precip_prob is not None else None,
        "season": season,
        "season_zh": SEASON_ZH.get(season, ""),
        "is_weekend": target_date.weekday() >= 5,
        "theme_label": MOOD_THEME_LABEL.get(mood, "日常精选"),
        "fetched_at": dt.datetime.now().isoformat(timespec="seconds"),
        "fetched_ts": now_ts,
        "from_cache": False,
    }
    snap["badge"] = build_weather_badge(snap)

    if cache_path:
        weather_map = cache_doc.get("weather") if isinstance(cache_doc.get("weather"), dict) else {}
        weather_map[city_clean] = snap
        cache_doc["weather"] = weather_map
        try:
            _atomic_write_json(cache_path, cache_doc)
        except Exception:
            pass

    return snap


def _md_distance(md1: str, md2: str) -> Optional[int]:
    try:
        m1, d1 = map(int, md1.split("-"))
        m2, d2 = map(int, md2.split("-"))
        days_before = [0, 0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
        doy1 = days_before[m1] + d1
        doy2 = days_before[m2] + d2
        diff = abs(doy1 - doy2)
        return min(diff, 365 - diff)
    except Exception:
        return None


def score_photo_for_weather(
    item: Dict[str, Any],
    weather: Dict[str, Any],
    today: dt.date,
    on_this_day_window_days: int = 14,
) -> Tuple[float, List[str]]:
    """
    基于 photos.db 中已有字段（caption / side / type / city / md / memory / beauty）
    为单张照片计算「今日天气共鸣分」并返回命中标签。
    """
    mood = str(weather.get("mood") or "cloudy")
    temp_feel = str(weather.get("temp_feel") or "mild")
    season = str(weather.get("season") or month_to_season(today.month))
    is_weekend = bool(weather.get("is_weekend", False))

    text_blob = " ".join(
        str(item.get(k) or "")
        for k in ("caption", "side", "type", "city", "path")
    )

    score = 0.0
    matched_tags: List[str] = []

    # 1) 基础品质分（回忆分 + 美观分）
    memory = float(item.get("memory") or 0.0)
    beauty = float(item.get("beauty") or 0.0)
    if memory > 0:
        score += memory * 0.45
    if beauty > 0:
        score += beauty * 0.25

    # 2) 天气氛围词匹配（带封顶避免堆词失真）
    mood_score = 0.0
    for kw, weight in MOOD_KEYWORDS.get(mood, {}).items():
        if kw in text_blob:
            mood_score += weight
            if len(matched_tags) < 3:
                matched_tags.append(kw)
    score += min(22.0, mood_score)

    # 3) 体感冷热共鸣
    feel_score = 0.0
    for kw, weight in TEMP_MODIFIER_KEYWORDS.get(temp_feel, {}).items():
        if kw in text_blob:
            feel_score += weight
            if len(matched_tags) < 4 and kw not in matched_tags:
                matched_tags.append(kw)
    score += min(10.0, feel_score)

    # 4) 季节共鸣（拍摄月份 + 季节词）
    photo_md = str(item.get("md") or "")
    if photo_md and "-" in photo_md:
        try:
            photo_month = int(photo_md.split("-")[0])
            if month_to_season(photo_month) == season:
                score += 6.0
                season_zh = SEASON_ZH.get(season, "")
                if season_zh and season_zh not in matched_tags:
                    matched_tags.append(f"同季{season_zh}")
        except Exception:
            pass

    season_kw_score = 0.0
    for kw, weight in SEASON_KEYWORDS.get(season, {}).items():
        if kw in text_blob:
            season_kw_score += weight
    score += min(8.0, season_kw_score)

    # 5) 历史同期加分（保留 InkTime “那年今日” 温度）
    target_md = f"{today.month:02d}-{today.day:02d}"
    if photo_md:
        dist = _md_distance(photo_md, target_md)
        if dist is not None and dist <= max(0, int(on_this_day_window_days)):
            score += 10.0 * (1.0 - dist / max(1, on_this_day_window_days + 1))
            matched_tags.append("那年今日")

    # 6) 周末优先旅行照
    if is_weekend and "旅行" in str(item.get("type") or ""):
        score += 4.0

    return round(score, 2), matched_tags


def _select_diverse_top(
    scored: List[Tuple[float, List[str], Dict[str, Any]]],
    count: int,
) -> List[Tuple[float, List[str], Dict[str, Any]]]:
    """在兼顾高分的前提下，优先跨拍摄日期挑选，避免 5 张全来自同一天。"""
    chosen: List[Tuple[float, List[str], Dict[str, Any]]] = []
    seen_dates: set[str] = set()
    leftovers: List[Tuple[float, List[str], Dict[str, Any]]] = []

    for entry in scored:
        dkey = str(entry[2].get("date") or entry[2].get("md") or "")
        if dkey and dkey not in seen_dates:
            chosen.append(entry)
            seen_dates.add(dkey)
            if len(chosen) >= count:
                return chosen
        else:
            leftovers.append(entry)

    for entry in leftovers:
        if len(chosen) >= count:
            break
        chosen.append(entry)
    return chosen


def _extract_json_block(text: str) -> Optional[Dict[str, Any]]:
    raw = (text or "").strip()
    if not raw:
        return None
    # 剥离 ```json ... ```
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, flags=re.DOTALL)
    if m:
        raw = m.group(1)
    else:
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end > start:
            raw = raw[start : end + 1]
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def ai_rerank_candidates(
    candidates: List[Dict[str, Any]],
    weather: Dict[str, Any],
    count: int,
    api_channels: Sequence[Dict[str, Any]],
    timeout: float = 15.0,
) -> Optional[Tuple[List[int], str, Dict[int, str]]]:
    """
    复用 config.py 现有 API_CHANNELS（如免费 gemini-3.5-flash-lite），
    从本地初筛的 Top 候选中做语义策展排序并生成今日选片导语。
    返回 (ordered_indices, summary_text, per_index_reasons) 或 None（失败时静默回退本地）。
    """
    if not candidates or not api_channels:
        return None

    cand_lines = []
    for i, it in enumerate(candidates):
        desc = str(it.get("caption") or "").strip().replace("\n", " ")[:90]
        side = str(it.get("side") or "").strip().replace("\n", " ")[:40]
        cand_lines.append(
            f"[{i}] 日期:{it.get('date') or '未知'} | 地点:{it.get('city') or '未知'} | "
            f"类型:{it.get('type') or '日常'} | 文案:{side} | 画面:{desc}"
        )

    w_desc = (
        f"城市:{weather.get('city') or '本地'}，天气:{weather.get('condition')}，"
        f"气温:{weather.get('temp_min')}~{weather.get('temp_max')}°C，"
        f"季节:{weather.get('season_zh')}，{'周末' if weather.get('is_weekend') else '工作日'}"
    )
    prompt = (
        "你是一位品味细腻的私人电子相框策展人。请根据今天的天气与季节氛围，"
        f"从下面 {len(candidates)} 张候选照片中挑选最应景且尽量来自不同日期/场景的 {min(count, len(candidates))} 张。\n"
        f"今日天气：{w_desc}\n\n"
        "候选照片：\n" + "\n".join(cand_lines) + "\n\n"
        "请只返回严格 JSON（不要多余解释）：\n"
        '{"picks": [0, 3, ...], "summary": "一句温暖的今日天气选片导语（不超过26个汉字）", '
        '"reasons": {"0": "不超过12字短理由"}}'
    )

    for ch in api_channels:
        api_url = str(ch.get("api_url") or "").strip()
        api_key = str(ch.get("api_key") or "").strip()
        model_name = str(ch.get("model_name") or "").strip()
        if not api_url or not model_name or api_key in ("", "YOUR_GEMINI_API_KEY"):
            continue
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload = {
            "model": model_name,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.4,
        }
        try:
            resp = requests.post(api_url, headers=headers, json=payload, timeout=timeout)
            if resp.status_code != 200:
                continue
            body = resp.json()
            content = body["choices"][0]["message"]["content"]
            parsed = _extract_json_block(content)
            if not parsed:
                continue
            raw_picks = parsed.get("picks")
            if not isinstance(raw_picks, list) or not raw_picks:
                continue
            valid_picks: List[int] = []
            for p in raw_picks:
                try:
                    idx = int(p)
                except Exception:
                    continue
                if 0 <= idx < len(candidates) and idx not in valid_picks:
                    valid_picks.append(idx)
            if not valid_picks:
                continue
            summary = str(parsed.get("summary") or "").strip()[:60]
            reasons_out: Dict[int, str] = {}
            raw_reasons = parsed.get("reasons")
            if isinstance(raw_reasons, dict):
                for k, v in raw_reasons.items():
                    try:
                        reasons_out[int(k)] = str(v).strip()[:30]
                    except Exception:
                        pass
            return valid_picks[:count], summary, reasons_out
        except Exception:
            continue

    return None


def choose_photos_with_weather(
    items: List[Dict[str, Any]],
    today: dt.date,
    weather: Dict[str, Any],
    count: int = 5,
    memory_threshold: float = 70.0,
    rng: Optional[random.Random] = None,
    on_this_day_window_days: int = 14,
    use_ai_rerank: bool = False,
    api_channels: Optional[Sequence[Dict[str, Any]]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    结合今日实时天气与照片内容进行智能选片。
    返回 (chosen_photos, selection_info)。
    """
    if not items:
        raise RuntimeError("没有任何可用照片")

    rand = rng if rng is not None else random.Random(today.toordinal())

    # 优先高分池（与原有逻辑一致），若不够则使用全库
    high_pool = [p for p in items if float(p.get("memory", -1.0)) >= max(0.0, memory_threshold - 10.0)]
    pool = high_pool if len(high_pool) >= min(count * 3, len(items)) else list(items)

    scored: List[Tuple[float, List[str], Dict[str, Any]]] = []
    for p in pool:
        base_score, tags = score_photo_for_weather(
            p, weather, today=today, on_this_day_window_days=on_this_day_window_days
        )
        # 每日固定种子的轻微抖动（±2.5 分），防止连续晴天每天都出同一批 5 张
        jitter = rand.uniform(-2.5, 2.5)
        scored.append((base_score + jitter, tags, p))

    scored.sort(key=lambda x: x[0], reverse=True)

    # 先挑出跨日期的 Top 15 候选供 AI 二次策展（或直接取 Top count）
    top_k = _select_diverse_top(scored, count=min(15, len(scored)))
    ai_used = False
    summary_text = f"今日{weather.get('badge') or weather.get('condition')} · {weather.get('theme_label') or '天气共鸣选片'}"
    chosen_photos: List[Dict[str, Any]] = []

    if use_ai_rerank and api_channels and len(top_k) > 1:
        cand_items = [entry[2] for entry in top_k]
        ai_res = ai_rerank_candidates(cand_items, weather=weather, count=count, api_channels=api_channels)
        if ai_res is not None:
            picks, ai_summary, ai_reasons = ai_res
            ai_used = True
            if ai_summary:
                summary_text = ai_summary
            used_idx: set[int] = set()
            for idx in picks:
                item_copy = dict(cand_items[idx])
                item_copy["weather_score"] = round(top_k[idx][0], 2)
                item_copy["weather_tags"] = list(top_k[idx][1])
                item_copy["weather_reason"] = ai_reasons.get(idx) or ("、".join(top_k[idx][1][:3]) if top_k[idx][1] else "AI 天气策展")
                chosen_photos.append(item_copy)
                used_idx.add(idx)
            # 若 AI 返回不足 count，按本地高分补足
            for idx, entry in enumerate(top_k):
                if len(chosen_photos) >= count:
                    break
                if idx in used_idx:
                    continue
                item_copy = dict(entry[2])
                item_copy["weather_score"] = round(entry[0], 2)
                item_copy["weather_tags"] = list(entry[1])
                item_copy["weather_reason"] = "、".join(entry[1][:3]) if entry[1] else "高分氛围匹配"
                chosen_photos.append(item_copy)

    if not chosen_photos:
        for sc, tags, item in top_k[:count]:
            item_copy = dict(item)
            item_copy["weather_score"] = round(sc, 2)
            item_copy["weather_tags"] = list(tags)
            item_copy["weather_reason"] = "、".join(tags[:3]) if tags else "高分氛围匹配"
            chosen_photos.append(item_copy)

    info: Dict[str, Any] = {
        "target_md": f"{today.month:02d}-{today.day:02d}",
        "used_md": "weather_curated",
        "day_offset": None,
        "candidate_count": len(top_k),
        "total_count_md": len(items),
        "threshold": memory_threshold,
        "fallback_global_max": False,
        "fallback_diverse": False,
        "weather_curated": True,
        "weather_ai_rerank": ai_used,
        "weather_summary": summary_text,
        "weather": {
            "city": weather.get("city", ""),
            "condition": weather.get("condition", ""),
            "mood": weather.get("mood", ""),
            "temp_min": weather.get("temp_min"),
            "temp_max": weather.get("temp_max"),
            "temp_current": weather.get("temp_current"),
            "badge": weather.get("badge", ""),
            "theme_label": weather.get("theme_label", ""),
        },
    }
    return chosen_photos, info
