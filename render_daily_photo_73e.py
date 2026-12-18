#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Waveshare RPi Zero PhotoPainter (7.3 寸 E6 六色墨水屏, 800x480) 每日相册渲染脚本：
- 从 photos.db / photo_scores 中选出“历史上的今天”高分照片
- 支持横屏 (800x480，默认) 与竖屏 (480x800) 双排版，默认同时生成双版本以便树莓派端一键切换
- 仅对照片区域进行色彩预处理 + E6 六色 Floyd-Steinberg 抖动；文字区域保持纯黑白锐利渲染，无彩色噪点
- 输出：
  - <BIN_OUTPUT_DIR>/73e/<orientation>/photo_<idx>.bin  (192,000 字节，800x480 物理显存排布，4bpp 高半字节在前)
  - <BIN_OUTPUT_DIR>/73e/<orientation>/photo_<idx>.png  (所见即所得 6 色预览图)
  - <BIN_OUTPUT_DIR>/73e/<orientation>/latest.bin & preview.png
  - <BIN_OUTPUT_DIR>/73e/meta.json                      (当日选片元数据与文件哈希)
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import hashlib
import json
import os
import random
import shutil
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps

from text_renderer import (
    FontRegistry,
    TextRenderer,
    TypographyConfig,
    VALID_SUPERSAMPLE_SCALES,
    VALID_TEXT_MODES,
    build_typography_from_ui_settings,
    composite_text_mask,
    load_ui_typography_settings,
    render_text_bar_layers,
)
from art_stylizer import (
    DEFAULT_CREATIVE_SETTINGS,
    load_creative_settings,
    normalize_creative_settings,
    stylize_photo_for_e6,
)
from weather_curator import (
    choose_photos_with_weather,
    fetch_weather_snapshot,
)
from oil_painting_gallery import (
    fit_image_adaptive,
    optimize_oil_painting_for_e6,
    pick_paintings_for_display,
)

import importlib.util
from types import SimpleNamespace

try:
    import config as cfg  # type: ignore
except ImportError:
    _example_path = Path(__file__).resolve().parent / "config-example.py"
    if _example_path.exists():
        _spec = importlib.util.spec_from_file_location("config_example", _example_path)
        if _spec and _spec.loader:
            cfg = importlib.util.module_from_spec(_spec)
            _spec.loader.exec_module(cfg)  # type: ignore
        else:
            cfg = SimpleNamespace()
    else:
        cfg = SimpleNamespace()

# ========== 物理屏幕与 E6 色板定义 ==========

EPD_WIDTH = 800
EPD_HEIGHT = 480
EPD_4BPP_BYTES = (EPD_WIDTH * EPD_HEIGHT) // 2  # 192,000 bytes

VALID_ORIENTATIONS = ("landscape", "portrait")

# 逻辑索引 0..5 -> E6 硬件 4-bit 索引 (匹配 Waveshare epd7in3e.py: 0黑 1白 2黄 3红 5蓝 6绿)
E6_HW_INDICES = (0, 1, 2, 3, 5, 6)

# 标准 sRGB 六色（用于直观查看或 standard 模式）
E6_PALETTE_STANDARD: Tuple[Tuple[int, int, int], ...] = (
    (0, 0, 0),        # 0: Black  -> hw 0
    (255, 255, 255),  # 1: White  -> hw 1
    (255, 255, 0),    # 2: Yellow -> hw 2
    (255, 0, 0),      # 3: Red    -> hw 3
    (0, 0, 255),      # 4: Blue   -> hw 5
    (0, 255, 0),      # 5: Green  -> hw 6
)

# 实测校准后的 E Ink Spectra 6 (E6) 反射显色（更贴近真实纸面观感，照片肤色/天空过渡更自然）
E6_PALETTE_CALIBRATED: Tuple[Tuple[int, int, int], ...] = (
    (25, 30, 33),     # 0: Black  -> hw 0
    (232, 232, 232),  # 1: White  -> hw 1
    (239, 222, 68),   # 2: Yellow -> hw 2
    (178, 19, 24),    # 3: Red    -> hw 3
    (33, 87, 186),    # 4: Blue   -> hw 5
    (18, 95, 32),     # 5: Green  -> hw 6
)

# 预生成 256 字节查表：用于 <1ms 原地交换单字节高低半字节（配合字节倒序即精确 180° 旋转）
_SWAP_NIBBLE_TABLE = bytes(((b & 0x0F) << 4) | (b >> 4) for b in range(256))

# 硬件索引 -> RGB 反向映射（用于将 4bpp BIN 解码回预览 PNG 以便调试/校验）
HW_INDEX_TO_RGB_CALIBRATED = {
    hw: rgb for hw, rgb in zip(E6_HW_INDICES, E6_PALETTE_CALIBRATED)
}
HW_INDEX_TO_RGB_STANDARD = {
    hw: rgb for hw, rgb in zip(E6_HW_INDICES, E6_PALETTE_STANDARD)
}

ROOT_DIR = Path(__file__).resolve().parent


# ========== 配置读取工具 ==========

def _resolve_path(val: str, default_rel: str) -> Path:
    raw = str(val or default_rel).strip() or default_rel
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = (ROOT_DIR / p).resolve()
    return p


def get_runtime_config() -> Dict[str, Any]:
    db_path = _resolve_path(getattr(cfg, "DB_PATH", "./photos.db"), "./photos.db")
    bin_output_dir = _resolve_path(getattr(cfg, "BIN_OUTPUT_DIR", "./output"), "./output")
    font_raw = str(getattr(cfg, "FONT_PATH", "") or "").strip()
    font_path = _resolve_path(font_raw, "") if font_raw else None

    default_orientation = str(getattr(cfg, "E6_DEFAULT_ORIENTATION", "landscape") or "landscape").strip().lower()
    if default_orientation not in VALID_ORIENTATIONS:
        default_orientation = "landscape"

    render_orientations_cfg = getattr(cfg, "E6_RENDER_ORIENTATIONS", ["landscape", "portrait"])
    if isinstance(render_orientations_cfg, str):
        render_orientations = [o.strip().lower() for o in render_orientations_cfg.split(",") if o.strip()]
    else:
        render_orientations = [str(o).strip().lower() for o in (render_orientations_cfg or [])]
    render_orientations = [o for o in render_orientations if o in VALID_ORIENTATIONS]
    if not render_orientations:
        render_orientations = [default_orientation]

    palette_mode = str(getattr(cfg, "E6_PALETTE_MODE", "calibrated") or "calibrated").strip().lower()
    if palette_mode not in ("calibrated", "standard"):
        palette_mode = "calibrated"

    crop_mode = str(getattr(cfg, "E6_CROP_MODE", "cover") or "cover").strip().lower()
    if crop_mode not in ("cover", "contain"):
        crop_mode = "cover"

    fallback_mode = str(getattr(cfg, "E6_DAILY_FALLBACK_MODE", "diverse") or "diverse").strip().lower()
    if fallback_mode not in ("diverse", "nearest_date"):
        fallback_mode = "diverse"

    on_this_day_window = max(0, int(getattr(cfg, "E6_ON_THIS_DAY_WINDOW_DAYS", 14) or 14))

    text_render_mode = str(getattr(cfg, "E6_TEXT_RENDER_MODE", "legacy") or "legacy").strip().lower()
    if text_render_mode not in VALID_TEXT_MODES:
        text_render_mode = "legacy"

    text_threshold_raw = getattr(cfg, "E6_TEXT_THRESHOLD", None)
    if text_threshold_raw is None:
        text_threshold = 128 if text_render_mode == "supersample" else 165
    else:
        text_threshold = max(1, min(254, int(text_threshold_raw)))

    text_supersample_scale = int(getattr(cfg, "E6_TEXT_SUPERSAMPLE_SCALE", 4) or 4)
    if text_supersample_scale not in VALID_SUPERSAMPLE_SCALES:
        text_supersample_scale = 4

    font_dirs_raw = getattr(cfg, "E6_FONT_DIRS", []) or []
    font_dirs = [_resolve_path(str(d), ".") for d in font_dirs_raw if str(d).strip()]

    typography_settings_path = bin_output_dir.parent / "typography_settings.json"
    ui_settings = load_ui_typography_settings(typography_settings_path)
    ui_typography_active = ui_settings is not None

    if ui_settings is not None:
        reg = FontRegistry(font_dirs)
        typography = build_typography_from_ui_settings(
            ui_settings,
            default_font=resolve_font_path(font_path),
            registry=reg,
        )
        text_render_mode = typography.default_mode
        text_threshold = typography.default_threshold
        text_supersample_scale = typography.default_supersample_scale
    else:
        typography_raw = getattr(cfg, "E6_TYPOGRAPHY", None)
        typography = TypographyConfig.from_dict(
            typography_raw if isinstance(typography_raw, dict) else None,
            default_font=font_path,
            default_mode=text_render_mode,
            default_threshold=text_threshold,
            default_supersample_scale=text_supersample_scale,
        )

    creative_settings_path = bin_output_dir.parent / "creative_settings.json"
    ui_creative = load_creative_settings(creative_settings_path)
    cfg_creative_defaults = {
        "display_source": getattr(cfg, "E6_DISPLAY_SOURCE", DEFAULT_CREATIVE_SETTINGS["display_source"]),
        "framing_mode": getattr(cfg, "E6_FRAMING_MODE", DEFAULT_CREATIVE_SETTINGS["framing_mode"]),
        "painting_genre": getattr(cfg, "E6_PAINTING_GENRE", DEFAULT_CREATIVE_SETTINGS["painting_genre"]),
        "painting_enhance": getattr(cfg, "E6_PAINTING_ENHANCE", DEFAULT_CREATIVE_SETTINGS["painting_enhance"]),
        "art_style": getattr(cfg, "E6_ART_STYLE", DEFAULT_CREATIVE_SETTINGS["art_style"]),
        "art_engine": getattr(cfg, "E6_ART_ENGINE", DEFAULT_CREATIVE_SETTINGS["art_engine"]),
        "art_intensity": getattr(cfg, "E6_ART_INTENSITY", DEFAULT_CREATIVE_SETTINGS["art_intensity"]),
        "art_ukiyoe_seal": getattr(cfg, "E6_ART_UKIYOE_SEAL", DEFAULT_CREATIVE_SETTINGS["art_ukiyoe_seal"]),
        "art_ai_model": getattr(cfg, "E6_ART_AI_MODEL", DEFAULT_CREATIVE_SETTINGS["art_ai_model"]),
        "art_ai_daily_limit": getattr(cfg, "E6_ART_AI_DAILY_LIMIT", DEFAULT_CREATIVE_SETTINGS["art_ai_daily_limit"]),
        "weather_enabled": getattr(cfg, "E6_WEATHER_ENABLED", DEFAULT_CREATIVE_SETTINGS["weather_enabled"]),
        "weather_city": getattr(cfg, "E6_WEATHER_CITY", DEFAULT_CREATIVE_SETTINGS["weather_city"]),
        "weather_ai_rerank": getattr(cfg, "E6_WEATHER_AI_RERANK", DEFAULT_CREATIVE_SETTINGS["weather_ai_rerank"]),
        "weather_show_badge": getattr(cfg, "E6_WEATHER_SHOW_BADGE", DEFAULT_CREATIVE_SETTINGS["weather_show_badge"]),
    }
    creative_settings = ui_creative if ui_creative is not None else normalize_creative_settings(cfg_creative_defaults)
    api_channels = list(getattr(cfg, "API_CHANNELS", []) or [])
    ai_image_api_key = str(getattr(cfg, "E6_AI_IMAGE_API_KEY", "") or "").strip()

    return {
        "db_path": db_path,
        "bin_output_dir": bin_output_dir,
        "font_path": font_path,
        "font_dirs": font_dirs,
        "memory_threshold": float(getattr(cfg, "MEMORY_THRESHOLD", 70.0) or 70.0),
        "daily_photo_quantity": max(1, int(getattr(cfg, "DAILY_PHOTO_QUANTITY", 5) or 5)),
        "default_orientation": default_orientation,
        "render_orientations": render_orientations,
        "palette_mode": palette_mode,
        "saturation": float(getattr(cfg, "E6_SATURATION", 1.20) or 1.20),
        "contrast": float(getattr(cfg, "E6_CONTRAST", 1.05) or 1.05),
        "sharpness": float(getattr(cfg, "E6_SHARPNESS", 1.10) or 1.10),
        "crop_mode": crop_mode,
        "daily_fallback_mode": fallback_mode,
        "on_this_day_window_days": on_this_day_window,
        "text_render_mode": text_render_mode,
        "text_threshold": text_threshold,
        "text_supersample_scale": text_supersample_scale,
        "typography": typography,
        "typography_settings_path": typography_settings_path,
        "ui_typography_settings": ui_settings,
        "ui_typography_active": ui_typography_active,
        "creative_settings": creative_settings,
        "creative_settings_path": creative_settings_path,
        "ui_creative_active": ui_creative is not None,
        "art_cache_dir": bin_output_dir.parent / "art_cache",
        "paintings_cache_dir": bin_output_dir.parent / "paintings_cache",
        "weather_cache_path": bin_output_dir.parent / "weather_cache.json",
        "api_channels": api_channels,
        "ai_image_api_key": ai_image_api_key,
    }


def resolve_font_path(configured: Optional[Path] = None) -> Optional[Path]:
    """优先使用配置字体，否则自动探测常见中文字体（Linux/RPi/macOS/Windows）。"""
    if configured and configured.exists() and configured.is_file():
        return configured

    # 1) 项目自带 resources/fonts/ 目录
    for folder in (ROOT_DIR / "resources" / "fonts", ROOT_DIR / "resource" / "fonts"):
        if folder.is_dir():
            for ext in ("*.ttf", "*.otf", "*.ttc"):
                matches = sorted(folder.glob(ext))
                if matches:
                    return matches[0]

    # 2) 常见系统 CJK 字体
    candidates = [
        "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "C:/Windows/Fonts/msyh.ttc",
    ]
    for c in candidates:
        p = Path(c)
        if p.exists() and p.is_file():
            return p

    return None


def _load_font(font_path: Optional[Path], size: int) -> ImageFont.ImageFont:
    if font_path is not None:
        try:
            return ImageFont.truetype(str(font_path), size)
        except Exception:
            pass
    return ImageFont.load_default()


# ========== DB 与 EXIF / 选片逻辑（与原项目保持一致） ==========

def extract_date_from_exif(exif_json: Optional[str]) -> str:
    if not exif_json:
        return ""
    try:
        data = json.loads(exif_json)
    except Exception:
        return ""
    dt_str = data.get("datetime")
    if not dt_str:
        return ""
    try:
        date_part = str(dt_str).split()[0]
        parts = date_part.replace(":", "-").split("-")
        if len(parts) >= 3:
            return f"{parts[0]}-{parts[1]}-{parts[2]}"
    except Exception:
        return ""
    return ""


def _get_table_columns(conn: sqlite3.Connection, table: str = "photo_scores") -> set[str]:
    try:
        return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    except Exception:
        return set()


def load_sim_rows(db_path: Path) -> List[Dict[str, Any]]:
    if not db_path.exists():
        raise SystemExit(f"找不到数据库文件: {db_path}")

    conn = sqlite3.connect(db_path)
    cols = _get_table_columns(conn, "photo_scores")
    cap_expr = "caption" if "caption" in cols else "NULL"
    type_expr = "type" if "type" in cols else "NULL"
    beauty_expr = "beauty_score" if "beauty_score" in cols else "NULL"

    c = conn.cursor()
    rows = c.execute(
        f"""
        SELECT path,
               exif_json,
               side_caption,
               memory_score,
               exif_gps_lat,
               exif_gps_lon,
               exif_city,
               {cap_expr},
               {type_expr},
               {beauty_expr}
        FROM photo_scores
        WHERE exif_json IS NOT NULL
        """
    ).fetchall()
    conn.close()

    items: List[Dict[str, Any]] = []
    for path, exif_json, side_caption, memory_score, gps_lat, gps_lon, exif_city, caption, ptype, beauty_score in rows:
        date_str = extract_date_from_exif(exif_json)
        if not date_str:
            continue
        if "screenshot" in str(path).lower():
            continue
        try:
            _, m, d = map(int, date_str.split("-"))
        except Exception:
            continue
        path_str = str(path)
        items.append(
            {
                "photo_id": compute_photo_id(path_str),
                "path": path_str,
                "date": date_str,
                "md": f"{m:02d}-{d:02d}",
                "side": side_caption or "",
                "caption": caption or "",
                "type": ptype or "",
                "memory": float(memory_score) if memory_score is not None else -1.0,
                "beauty": float(beauty_score) if beauty_score is not None else -1.0,
                "lat": gps_lat,
                "lon": gps_lon,
                "city": exif_city or "",
            }
        )
    return items


def md_to_day_of_year(md: str) -> Optional[int]:
    try:
        m, d = map(int, md.split("-"))
        days_before = [0, 0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
        if m < 1 or m > 12:
            return None
        return days_before[m] + d
    except Exception:
        return None


def day_of_year_to_md(day: int) -> str:
    base = dt.date(2001, 1, 1) + dt.timedelta(days=day - 1)
    return f"{base.month:02d}-{base.day:02d}"


def _sample_diverse_across_dates(
    items: List[Dict[str, Any]],
    count: int,
    memory_threshold: float,
    rand: random.Random,
) -> List[Dict[str, Any]]:
    """跨拍摄日期均匀混选高分照片，避免相册日期稀疏时连续数月停留在同一天。"""
    high = [p for p in items if p.get("memory", -1.0) > memory_threshold]
    pool = high if len(high) >= min(count, len(items)) else list(items)

    by_date: Dict[str, List[Dict[str, Any]]] = {}
    for p in pool:
        key = p.get("date") or p.get("md") or "unknown"
        by_date.setdefault(key, []).append(p)
    for arr in by_date.values():
        rand.shuffle(arr)

    date_keys = list(by_date.keys())
    rand.shuffle(date_keys)

    chosen: List[Dict[str, Any]] = []
    # 轮询不同日期，每个日期先抽 1 张，保证同一批尽量来自不同相册/回忆
    while len(chosen) < count and date_keys:
        next_keys: List[str] = []
        for k in date_keys:
            if len(chosen) >= count:
                break
            arr = by_date[k]
            if arr:
                chosen.append(arr.pop())
            if arr:
                next_keys.append(k)
        date_keys = next_keys

    # 若高分池不足 count，用其余照片补齐
    if len(chosen) < count:
        chosen_paths = {p["path"] for p in chosen}
        rest = [p for p in items if p["path"] not in chosen_paths]
        rand.shuffle(rest)
        chosen.extend(rest[: count - len(chosen)])
    return chosen


def choose_photos_for_today(
    items: List[Dict[str, Any]],
    today: dt.date,
    count: int = 5,
    memory_threshold: float = 70.0,
    rng: Optional[random.Random] = None,
    fallback_mode: str = "diverse",
    on_this_day_window_days: int = 14,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    if not items:
        raise RuntimeError("没有任何可用照片")

    rand = rng if rng is not None else random.Random(today.toordinal())
    by_md: Dict[str, List[Dict[str, Any]]] = {}
    for it in items:
        by_md.setdefault(it["md"], []).append(it)
    for arr in by_md.values():
        arr.sort(key=lambda x: x.get("memory", -1.0), reverse=True)

    target_md = f"{today.month:02d}-{today.day:02d}"
    target_doy = md_to_day_of_year(target_md)
    if target_doy is None:
        raise RuntimeError(f"无法解析今天的月日: {target_md}")

    max_offset = min(365, max(0, int(on_this_day_window_days)) + 1) if fallback_mode == "diverse" else 365

    for offset in range(0, max_offset):
        doy = target_doy - offset
        if doy <= 0:
            doy += 365
        md = day_of_year_to_md(doy)
        arr = by_md.get(md, [])
        if not arr:
            continue
        candidates = [p for p in arr if p.get("memory", -1.0) > memory_threshold]
        if not candidates:
            continue

        if len(candidates) >= count:
            chosen_list = rand.sample(candidates, count)
        else:
            chosen_list = list(candidates)
            for extra in arr:
                if extra in chosen_list:
                    continue
                chosen_list.append(extra)
                if len(chosen_list) >= count:
                    break

        info = {
            "target_md": target_md,
            "used_md": md,
            "day_offset": -offset,
            "candidate_count": len(candidates),
            "total_count_md": len(arr),
            "threshold": memory_threshold,
            "fallback_global_max": False,
            "fallback_diverse": False,
        }
        return chosen_list, info

    if fallback_mode == "diverse":
        chosen_list = _sample_diverse_across_dates(items, count=count, memory_threshold=memory_threshold, rand=rand)
        info = {
            "target_md": target_md,
            "used_md": "diverse",
            "day_offset": None,
            "candidate_count": len(chosen_list),
            "total_count_md": len(items),
            "threshold": memory_threshold,
            "fallback_global_max": False,
            "fallback_diverse": True,
        }
        return chosen_list, info

    sorted_all = sorted(items, key=lambda x: x.get("memory", -1.0), reverse=True)
    chosen_list = sorted_all[:count]
    info = {
        "target_md": target_md,
        "used_md": chosen_list[0]["md"] if chosen_list else "",
        "day_offset": None,
        "candidate_count": len(chosen_list),
        "total_count_md": len(items),
        "threshold": memory_threshold,
        "fallback_global_max": True,
        "fallback_diverse": False,
    }
    return chosen_list, info


# ========== 文案排版与图像合成 ==========

def wrap_text_chinese(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_width: int,
    max_lines: int,
) -> List[str]:
    if not text:
        return []
    lines: List[str] = []
    line = ""
    for ch in text:
        if ch in ("\r", "\n"):
            if line:
                lines.append(line)
                line = ""
                if len(lines) >= max_lines:
                    break
            continue
        test = line + ch
        if draw.textlength(test, font=font) <= max_width:
            line = test
        else:
            if line:
                lines.append(line)
            line = ch
            if len(lines) >= max_lines:
                break
    if line and len(lines) < max_lines:
        lines.append(line)
    return lines


def format_date_display(date_str: str) -> str:
    if not date_str:
        return ""
    parts = date_str.split("-")
    if len(parts) < 3:
        return date_str
    try:
        return f"{parts[0]}.{int(parts[1])}.{int(parts[2])}"
    except Exception:
        return date_str


def format_location(lat: Any, lon: Any, city: str) -> str:
    if city and str(city).strip():
        return str(city).strip()
    if lat is None or lon is None:
        return ""
    try:
        return f"{float(lat):.5f}, {float(lon):.5f}"
    except Exception:
        return ""


def _fit_photo_to_area(
    img: Image.Image,
    area_w: int,
    area_h: int,
    crop_mode: str = "cover",
) -> Image.Image:
    img_w, img_h = img.size
    if img_w <= 0 or img_h <= 0:
        raise RuntimeError(f"图片尺寸非法: {img.size}")

    if crop_mode == "contain":
        scale = min(area_w / img_w, area_h / img_h)
        draw_w = max(1, int(round(img_w * scale)))
        draw_h = max(1, int(round(img_h * scale)))
        resized = img.resize((draw_w, draw_h), Image.Resampling.LANCZOS)
        bg = Image.new("RGB", (area_w, area_h), (255, 255, 255))
        bg.paste(resized, ((area_w - draw_w) // 2, (area_h - draw_h) // 2))
        return bg

    # 默认 cover：铺满居中裁剪，无黑边
    scale = max(area_w / img_w, area_h / img_h)
    draw_w = max(area_w, int(round(img_w * scale)))
    draw_h = max(area_h, int(round(img_h * scale)))
    resized = img.resize((draw_w, draw_h), Image.Resampling.LANCZOS)
    left = max(0, (draw_w - area_w) // 2)
    top = max(0, (draw_h - area_h) // 2)
    return resized.crop((left, top, left + area_w, top + area_h))


def _enhance_photo(
    img: Image.Image,
    saturation: float = 1.20,
    contrast: float = 1.05,
    sharpness: float = 1.10,
) -> Image.Image:
    out = img
    if abs(saturation - 1.0) > 1e-3:
        out = ImageEnhance.Color(out).enhance(saturation)
    if abs(contrast - 1.0) > 1e-3:
        out = ImageEnhance.Contrast(out).enhance(contrast)
    if abs(sharpness - 1.0) > 1e-3:
        out = ImageEnhance.Sharpness(out).enhance(sharpness)
    return out


def _merge_date_and_weather(date_display: str, weather_badge: str) -> str:
    d = (date_display or "").strip()
    w = (weather_badge or "").strip()
    if d and w:
        return f"{d} · {w}"
    return d or w


def _render_text_bar_l(
    item: Dict[str, Any],
    width: int,
    height: int,
    orientation: str,
    font_path: Optional[Path],
    weather_badge: str = "",
) -> Image.Image:
    """
    把底部文字区单独渲染为灰度图 ("L", 白底 255 + 黑字 0)，
    后续做干净的二值阈值映射，确保中文字笔画锐利、无红黄蓝彩色抖动噪点。
    """
    bar = Image.new("L", (width, height), 255)
    draw = ImageDraw.Draw(bar)

    padding_x = 24
    text_width = width - 2 * padding_x
    side_text = (item.get("side") or "").strip()
    date_display = _merge_date_and_weather(format_date_display(item.get("date") or ""), weather_badge)
    loc_display = format_location(item.get("lat"), item.get("lon"), item.get("city") or "")

    # 顶部分隔细线，增强照片与纸面留白区的层次感
    draw.line([(0, 0), (width - 1, 0)], fill=0, width=1)

    if orientation == "landscape":
        # 800x84 底部文字栏：1行文案时视觉舒展，超长自动缩字号折2行避免与日期重叠
        font_cap_lg = _load_font(font_path, 22)
        lines = wrap_text_chinese(draw, side_text, font_cap_lg, text_width, max_lines=2)
        if len(lines) <= 1:
            font_cap = font_cap_lg
            font_meta = _load_font(font_path, 18)
            if lines:
                draw.text((padding_x, 12), lines[0], font=font_cap, fill=0)
            meta_y = 50
        else:
            font_cap = _load_font(font_path, 19)
            font_meta = _load_font(font_path, 16)
            lines = wrap_text_chinese(draw, side_text, font_cap, text_width, max_lines=2)
            y = 7
            for line in lines:
                draw.text((padding_x, y), line, font=font_cap, fill=0)
                y += 22
            meta_y = 56
    else:
        # 480x100 底部文字栏：延续原版 InkTime 竖屏风格
        font_cap = _load_font(font_path, 22)
        font_meta = _load_font(font_path, 20)
        y = 10
        if side_text:
            lines = wrap_text_chinese(draw, side_text, font_cap, text_width, max_lines=2)
            for line in lines:
                draw.text((padding_x, y), line, font=font_cap, fill=0)
                y += 25
        meta_y = 66

    if date_display:
        draw.text((padding_x, meta_y), date_display, font=font_meta, fill=0)

    if loc_display:
        loc_w = draw.textlength(loc_display, font=font_meta)
        loc_x = max(padding_x, int(round(padding_x + text_width - loc_w)))
        draw.text((loc_x, meta_y), loc_display, font=font_meta, fill=0)

    return bar


# ========== E6 六色量化、4bpp 打包与旋转 ==========

def _build_palette_image(palette_mode: str = "calibrated") -> Image.Image:
    palette = E6_PALETTE_CALIBRATED if palette_mode == "calibrated" else E6_PALETTE_STANDARD
    pal_img = Image.new("P", (1, 1))
    flat: List[int] = []
    for r, g, b in palette:
        flat.extend((r, g, b))
    pal_img.putpalette(flat)
    return pal_img


def render_e6_indexed(
    item: Dict[str, Any],
    orientation: str = "landscape",
    palette_mode: str = "calibrated",
    font_path: Optional[Path] = None,
    saturation: float = 1.20,
    contrast: float = 1.05,
    sharpness: float = 1.10,
    crop_mode: str = "cover",
    text_threshold: int = 165,
    text_mode: Optional[str] = None,
    supersample_scale: int = 4,
    typography: Optional[TypographyConfig] = None,
    text_renderer: Optional[TextRenderer] = None,
    creative_settings: Optional[Dict[str, Any]] = None,
    art_cache_dir: Optional[Path] = None,
    api_channels: Optional[Sequence[Dict[str, Any]]] = None,
    ai_image_api_key: str = "",
    allow_ai_call: bool = True,
    weather_badge: str = "",
    art_meta_out: Optional[Dict[str, Any]] = None,
) -> Image.Image:
    """
    渲染并量化为 6 色索引图（PIL mode="P"，索引值严格位于 0..5，对应 E6_HW_INDICES）：
    - 图片层：可选艺术风格重绘（孔版印刷/浮世绘/波普漫画，本地或 AI）+ 六色校准调色板 Floyd-Steinberg 抖动量化
    - 文字层：在屏幕原生分辨率上独立渲染 1-bit Mask，并在图片量化完成后直接写入 E6 原生色索引；
      合成后绝不再执行缩放、抖动或二次量化
    - landscape: 返回 800x480
    - portrait:  返回 480x800（正立方向，方便保存预览图；导出 BIN 时再旋转至 800x480 物理显存方向）
    """
    if orientation not in VALID_ORIENTATIONS:
        raise ValueError(f"不支持的方向: {orientation}，应为 {VALID_ORIENTATIONS}")

    resolved_font = resolve_font_path(font_path)

    effective_mode = (text_mode or (typography.default_mode if typography is not None else "legacy")).strip().lower()
    if effective_mode not in VALID_TEXT_MODES:
        effective_mode = "legacy"

    if typography is not None:
        typo = copy.deepcopy(typography)
        if text_mode is not None:
            typo.default_mode = effective_mode
        if font_path is not None and typo.default_font is None:
            typo.default_font = resolved_font
        if typo.default_font is None:
            typo.default_font = resolved_font
    else:
        typo = TypographyConfig.from_dict(
            None,
            default_font=resolved_font,
            default_mode=effective_mode,
            default_threshold=text_threshold,
            default_supersample_scale=supersample_scale,
        )

    if orientation == "landscape":
        canvas_w, canvas_h = EPD_WIDTH, EPD_HEIGHT
        text_h = typo.landscape_bar_height
    else:
        canvas_w, canvas_h = EPD_HEIGHT, EPD_WIDTH
        text_h = typo.portrait_bar_height

    photo_h = canvas_h - text_h

    img_path = Path(item["path"])
    if not img_path.exists():
        raise RuntimeError(f"图片不存在: {img_path}")

    with Image.open(img_path) as raw_img:
        photo = ImageOps.exif_transpose(raw_img).convert("RGB")

    is_painting = bool(item.get("is_painting"))
    if creative_settings is not None:
        effective_framing = str(creative_settings.get("framing_mode") or "smart_mat").strip().lower()
    elif is_painting:
        effective_framing = "smart_mat"
    else:
        effective_framing = crop_mode

    src_w, src_h = photo.size
    from oil_painting_gallery import resolve_framing_action

    resolved_action = resolve_framing_action(effective_framing, src_w, src_h, canvas_w, photo_h)
    is_non_crop_mode = resolved_action in ("museum_mat", "contain")

    art_style = str((creative_settings or {}).get("art_style") or "none").strip().lower()
    applied_framing = resolved_action

    if is_painting:
        # 世界油画：先做油画专属 E6 显色与笔触优化，再以智能装裱/原比例留白呈现（保持留白与框线锐利）
        penh = str((creative_settings or {}).get("painting_enhance") or "medium").strip().lower()
        oil_opt = optimize_oil_painting_for_e6(photo, enhance_strength=penh)
        photo_prepared, applied_framing = fit_image_adaptive(
            oil_opt,
            canvas_w,
            photo_h,
            framing_mode=effective_framing,
            gold_accent=True,
        )
        if isinstance(art_meta_out, dict):
            art_meta_out.update(
                {
                    "style": "oil_painting",
                    "actual_engine": "oil_e6",
                    "framing_applied": applied_framing,
                }
            )
    elif creative_settings and art_style != "none":
        pid = str(item.get("photo_id") or compute_photo_id(str(img_path)))
        if is_non_crop_mode:
            # 原比例留白 / 美术馆卡纸模式：先对完整原图按实际显示尺寸做风格化，再放入干净纯白底，绝不污染留白
            if resolved_action == "museum_mat":
                pad_y = max(12, min(22, int(round(photo_h * 0.045))))
                pad_x = max(16, min(28, int(round(canvas_w * 0.04))))
                inner_w = max(32, canvas_w - 2 * pad_x)
                inner_h = max(32, photo_h - 2 * pad_y)
            else:
                inner_w, inner_h = canvas_w, photo_h
            sc = min(inner_w / float(src_w), inner_h / float(src_h))
            inner_img = photo.resize(
                (max(1, int(round(src_w * sc))), max(1, int(round(src_h * sc)))),
                Image.Resampling.LANCZOS,
            )
            styled_inner, art_meta = stylize_photo_for_e6(
                inner_img,
                settings=creative_settings,
                photo_id=pid,
                orientation=orientation,
                cache_dir=art_cache_dir,
                api_channels=api_channels,
                explicit_api_key=ai_image_api_key,
                allow_ai_call=allow_ai_call,
            )
            photo_prepared, applied_framing = fit_image_adaptive(
                styled_inner,
                canvas_w,
                photo_h,
                framing_mode=resolved_action,
                gold_accent=False,
            )
        else:
            photo_fitted, applied_framing = fit_image_adaptive(
                photo,
                canvas_w,
                photo_h,
                framing_mode=effective_framing,
                gold_accent=False,
            )
            photo_prepared, art_meta = stylize_photo_for_e6(
                photo_fitted,
                settings=creative_settings,
                photo_id=pid,
                orientation=orientation,
                cache_dir=art_cache_dir,
                api_channels=api_channels,
                explicit_api_key=ai_image_api_key,
                allow_ai_call=allow_ai_call,
            )
        art_meta["framing_applied"] = applied_framing
        if isinstance(art_meta_out, dict):
            art_meta_out.update(art_meta)
    else:
        if is_non_crop_mode:
            photo_enh = _enhance_photo(
                photo,
                saturation=saturation,
                contrast=contrast,
                sharpness=sharpness,
            )
            photo_prepared, applied_framing = fit_image_adaptive(
                photo_enh,
                canvas_w,
                photo_h,
                framing_mode=resolved_action,
                gold_accent=False,
            )
        else:
            photo_fitted, applied_framing = fit_image_adaptive(
                photo,
                canvas_w,
                photo_h,
                framing_mode=effective_framing,
                gold_accent=False,
            )
            photo_prepared = _enhance_photo(
                photo_fitted,
                saturation=saturation,
                contrast=contrast,
                sharpness=sharpness,
            )
        if isinstance(art_meta_out, dict):
            art_meta_out["framing_applied"] = applied_framing

    # 1) 仅对照片区域执行 C 级 Floyd-Steinberg 六色抖动
    pal_img = _build_palette_image(palette_mode)
    photo_q = photo_prepared.quantize(palette=pal_img, dither=Image.Dither.FLOYDSTEINBERG)

    # 2) 建立原生分辨率 P 模式画布并先写入已量化照片层
    canvas_p = Image.new("P", (canvas_w, canvas_h), color=int(typo.bar_bg_color_index))
    canvas_p.putpalette(pal_img.getpalette())
    canvas_p.paste(photo_q, (0, 0))

    # 3) 独立生成原生分辨率 1-bit 文字图层并直接写入 E6 原生调色板索引（无二次抖动/缩放）
    is_pure_legacy_baseline = (
        effective_mode == "legacy"
        and typography is None
        and text_h == (84 if orientation == "landscape" else 100)
    )
    if is_pure_legacy_baseline:
        text_bar_l = _render_text_bar_l(
            item,
            canvas_w,
            text_h,
            orientation,
            resolved_font,
            weather_badge=weather_badge,
        )
        mask_1bit = text_bar_l.point([255 if v < text_threshold else 0 for v in range(256)], mode="1")
        composite_text_mask(
            canvas_p,
            mask_1bit,
            (0, photo_h),
            fg_index=0,
            bg_index=1,
            fill_bg=True,
        )
    else:
        date_display = _merge_date_and_weather(format_date_display(item.get("date") or ""), weather_badge)
        loc_display = format_location(item.get("lat"), item.get("lon"), item.get("city") or "")
        layers = render_text_bar_layers(
            side_text=item.get("side") or "",
            date_display=date_display,
            loc_display=loc_display,
            width=canvas_w,
            height=text_h,
            orientation=orientation,
            typography=typo,
            renderer=text_renderer,
        )
        for idx_layer, (mask_1bit, fg_idx) in enumerate(layers):
            composite_text_mask(
                canvas_p,
                mask_1bit,
                (0, photo_h),
                fg_index=fg_idx,
                bg_index=int(typo.bar_bg_color_index),
                fill_bg=(idx_layer == 0),
            )

    return canvas_p


def indexed_to_preview_rgb(indexed_img: Image.Image, palette_mode: str = "calibrated") -> Image.Image:
    """将 0..5 索引图转为 RGB 预览图。"""
    pal_img = _build_palette_image(palette_mode)
    out = indexed_img.copy()
    out.putpalette(pal_img.getpalette())
    return out.convert("RGB")


def pack_e6_4bpp(indexed_img: Image.Image) -> bytes:
    """
    将 0..5 六色索引图打包为 Waveshare epd7in3e 硬件所需的 4bpp 显存数据（192,000 字节）：
    - 若输入为竖屏 (480x800)，自动逆时针旋转 90° 至物理面板方向 (800x480)（与官方 epd7in3e.py 一致）
    - 高半字节为左像素，低半字节为右像素：(hw0 << 4) | hw1
    - 仅输出合法硬件索引 {0, 1, 2, 3, 5, 6}
    """
    w, h = indexed_img.size
    if (w, h) == (EPD_WIDTH, EPD_HEIGHT):
        panel_img = indexed_img
    elif (w, h) == (EPD_HEIGHT, EPD_WIDTH):
        panel_img = indexed_img.rotate(90, expand=True)
    else:
        raise RuntimeError(f"非法尺寸 {indexed_img.size}，应为 {(EPD_WIDTH, EPD_HEIGHT)} 或 {(EPD_HEIGHT, EPD_WIDTH)}")

    if panel_img.mode != "P":
        raise RuntimeError(f"pack_e6_4bpp 需要 mode='P' 索引图，当前为 {panel_img.mode}")

    raw_idx = panel_img.tobytes()
    hw_map = bytes(E6_HW_INDICES)
    # 映射到硬件 nibble 值（0,1,2,3,5,6）
    mapped = bytes(hw_map[b] if b < 6 else 1 for b in raw_idx)

    # 每 2 像素打包成 1 字节，高半字节在前
    evens = mapped[0::2]
    odds = mapped[1::2]
    packed = bytes((a << 4) | b for a, b in zip(evens, odds))
    if len(packed) != EPD_4BPP_BYTES:
        raise RuntimeError(f"打包长度异常: {len(packed)} != {EPD_4BPP_BYTES}")
    return packed


def rotate_4bpp_180(raw_4bpp: bytes) -> bytes:
    """
    对 800x480 4bpp 显存数据执行精确 180° 旋转（<1ms）：
    字节整体反转 + 单字节高低半字节互换。
    """
    if len(raw_4bpp) != EPD_4BPP_BYTES:
        raise ValueError(f"4bpp 数据长度必须为 {EPD_4BPP_BYTES}，当前 {len(raw_4bpp)}")
    return raw_4bpp[::-1].translate(_SWAP_NIBBLE_TABLE)


def decode_4bpp_to_rgb(raw_4bpp: bytes, palette_mode: str = "calibrated") -> Image.Image:
    """将 192,000 字节 4bpp BIN 反向还原为 800x480 RGB 图像（供仿真器与单测验证）。"""
    if len(raw_4bpp) != EPD_4BPP_BYTES:
        raise ValueError(f"4bpp 数据长度必须为 {EPD_4BPP_BYTES}，当前 {len(raw_4bpp)}")

    color_map = HW_INDEX_TO_RGB_CALIBRATED if palette_mode == "calibrated" else HW_INDEX_TO_RGB_STANDARD
    rgb_bytes = bytearray(EPD_WIDTH * EPD_HEIGHT * 3)
    pos = 0
    for byte in raw_4bpp:
        hi = (byte >> 4) & 0x0F
        lo = byte & 0x0F
        r0, g0, b0 = color_map.get(hi, (255, 255, 255))
        r1, g1, b1 = color_map.get(lo, (255, 255, 255))
        rgb_bytes[pos] = r0
        rgb_bytes[pos + 1] = g0
        rgb_bytes[pos + 2] = b0
        rgb_bytes[pos + 3] = r1
        rgb_bytes[pos + 4] = g1
        rgb_bytes[pos + 5] = b1
        pos += 6
    return Image.frombytes("RGB", (EPD_WIDTH, EPD_HEIGHT), bytes(rgb_bytes))


# ========== 批量导出主流程 ==========

def render_daily_batch(
    today: Optional[dt.date] = None,
    orientations: Optional[Sequence[str]] = None,
    count: Optional[int] = None,
    palette_mode: Optional[str] = None,
    db_path: Optional[Path] = None,
    output_root: Optional[Path] = None,
    paintings_cache_dir: Optional[Path] = None,
    font_path: Optional[Path] = None,
    rng: Optional[random.Random] = None,
    text_mode: Optional[str] = None,
    text_threshold: Optional[int] = None,
    supersample_scale: Optional[int] = None,
    typography: Optional[TypographyConfig] = None,
    creative_settings: Optional[Dict[str, Any]] = None,
    weather_snapshot: Optional[Dict[str, Any]] = None,
    allow_ai_call: bool = True,
) -> Dict[str, Any]:
    rc = get_runtime_config()
    target_date = today or dt.date.today()
    target_orientations = list(orientations) if orientations else rc["render_orientations"]
    target_count = count if count is not None else rc["daily_photo_quantity"]
    target_palette = palette_mode or rc["palette_mode"]
    target_db = db_path or rc["db_path"]
    target_out_root = output_root or rc["bin_output_dir"]
    target_out_base = target_out_root / "73e"
    target_paintings_cache = (
        paintings_cache_dir
        if paintings_cache_dir is not None
        else (target_out_root.parent / "paintings_cache" if output_root is not None else rc["paintings_cache_dir"])
    )
    target_font = font_path if font_path is not None else rc["font_path"]
    target_text_mode = text_mode or rc["text_render_mode"]
    target_text_threshold = text_threshold if text_threshold is not None else rc["text_threshold"]
    target_ss = supersample_scale if supersample_scale is not None else rc["text_supersample_scale"]
    target_typo = typography if typography is not None else (
        rc["typography"]
        if (rc["text_render_mode"] != "legacy" or rc.get("ui_typography_active") or getattr(cfg, "E6_TYPOGRAPHY", None))
        else None
    )
    target_creative = (
        normalize_creative_settings(creative_settings)
        if creative_settings is not None
        else rc["creative_settings"]
    )
    display_source = str(target_creative.get("display_source") or "photos")
    painting_genre = str(target_creative.get("painting_genre") or "all")
    art_cache_dir = target_out_root.parent / "art_cache"
    weather_cache_path = target_out_root.parent / "weather_cache.json"
    tr = TextRenderer(FontRegistry(rc["font_dirs"]))

    photos: List[Dict[str, Any]] = []
    info: Dict[str, Any] = {}
    weather_badge = ""

    # 1) 根据内容源（我的个人相册 / 世界名画油画展 / 混播）组织当日候选列表
    if display_source == "paintings":
        pref_orient = target_orientations[0] if target_orientations else rc["default_orientation"]
        painting_picks = pick_paintings_for_display(
            cache_dir=target_paintings_cache,
            count=target_count,
            orientation=pref_orient,
            genre=painting_genre,
            rng=rng,
            allow_download=True,
        )
        if painting_picks:
            photos = painting_picks
            info = {
                "display_source": "paintings",
                "painting_genre": painting_genre,
                "candidate_count": len(painting_picks),
                "weather_curated": False,
            }

    if not photos:
        items = load_sim_rows(target_db)
        if not items:
            raise SystemExit("没有可用照片（exif_json 为空或解析失败）。")

        # 懂天气选片（未开启或天气获取失败时无缝回退原有选片逻辑）
        active_weather: Optional[Dict[str, Any]] = None
        if target_creative.get("weather_enabled"):
            active_weather = weather_snapshot
            if active_weather is None:
                active_weather = fetch_weather_snapshot(
                    city=str(target_creative.get("weather_city") or "上海"),
                    cache_path=weather_cache_path,
                    today=target_date,
                )
            if active_weather and target_creative.get("weather_show_badge", True):
                weather_badge = str(active_weather.get("badge") or "")

        if active_weather is not None:
            photos, info = choose_photos_with_weather(
                items,
                target_date,
                weather=active_weather,
                count=target_count,
                memory_threshold=rc["memory_threshold"],
                rng=rng,
                on_this_day_window_days=rc["on_this_day_window_days"],
                use_ai_rerank=bool(target_creative.get("weather_ai_rerank", True)),
                api_channels=rc["api_channels"],
            )
        else:
            photos, info = choose_photos_for_today(
                items,
                target_date,
                count=target_count,
                memory_threshold=rc["memory_threshold"],
                rng=rng,
                fallback_mode=rc["daily_fallback_mode"],
                on_this_day_window_days=rc["on_this_day_window_days"],
            )
            if target_creative.get("weather_enabled"):
                info["weather_curated"] = False
                info["weather_fallback"] = True

        if display_source == "paintings":
            info["paintings_fallback_to_photos"] = True
        elif display_source == "mixed" and target_count >= 2:
            painting_slots = max(1, target_count // 2)
            pref_orient = target_orientations[0] if target_orientations else rc["default_orientation"]
            painting_picks = pick_paintings_for_display(
                cache_dir=target_paintings_cache,
                count=painting_slots,
                orientation=pref_orient,
                genre=painting_genre,
                rng=rng,
                allow_download=True,
            )
            if painting_picks:
                mixed_list: List[Dict[str, Any]] = []
                p_idx = 0
                o_idx = 0
                while len(mixed_list) < target_count and (p_idx < len(photos) or o_idx < len(painting_picks)):
                    if p_idx < len(photos):
                        mixed_list.append(photos[p_idx])
                        p_idx += 1
                    if len(mixed_list) < target_count and o_idx < len(painting_picks):
                        mixed_list.append(painting_picks[o_idx])
                        o_idx += 1
                photos = mixed_list
                info["display_source"] = "mixed"
                info["mixed_paintings"] = o_idx
        else:
            info["display_source"] = "photos"

    if not photos:
        raise SystemExit("选片结果为空。")

    target_out_base.mkdir(parents=True, exist_ok=True)

    meta_photos: List[Dict[str, Any]] = []
    for idx, chosen in enumerate(photos):
        entry: Dict[str, Any] = {
            "index": idx,
            "photo_id": chosen.get("photo_id") or compute_photo_id(chosen["path"]),
            "is_painting": bool(chosen.get("is_painting")),
            "date": chosen["date"],
            "md": chosen["md"],
            "memory": chosen["memory"],
            "city": chosen.get("city", ""),
            "side": chosen.get("side", ""),
            "weather_reason": chosen.get("weather_reason", ""),
            "files": {},
        }
        if chosen.get("is_painting"):
            entry["painting_id"] = chosen.get("painting_id", "")
            entry["title_zh"] = chosen.get("title_zh", "")
            entry["artist_zh"] = chosen.get("artist_zh", "")
            entry["year"] = chosen.get("year", "")
            entry["museum_zh"] = chosen.get("museum_zh", "")
            entry["genre"] = chosen.get("genre", "")
        meta_photos.append(entry)

    last_art_meta: Dict[str, Any] = {}
    for orient in target_orientations:
        if orient not in VALID_ORIENTATIONS:
            continue
        orient_dir = target_out_base / orient
        orient_dir.mkdir(parents=True, exist_ok=True)

        for idx, chosen in enumerate(photos):
            art_meta_this: Dict[str, Any] = {}
            # 世界油画底部为「《画名》· 画家 | 年代 · 博物馆」展签，避免天气角标挤占展签排版
            item_weather_badge = "" if chosen.get("is_painting") else weather_badge
            # 为保护 AI 付费配额，每日批量渲染仅对主图 photo_0 主动发起新 AI 生成；
            # 其余候选若已命中缓存则直接复用 AI 缓存，否则自动走本地艺术风格引擎。
            indexed_img = render_e6_indexed(
                chosen,
                orientation=orient,
                palette_mode=target_palette,
                font_path=target_font,
                saturation=rc["saturation"],
                contrast=rc["contrast"],
                sharpness=rc["sharpness"],
                crop_mode=rc["crop_mode"],
                text_threshold=target_text_threshold,
                text_mode=target_text_mode,
                supersample_scale=target_ss,
                typography=target_typo,
                text_renderer=tr,
                creative_settings=target_creative,
                art_cache_dir=art_cache_dir,
                api_channels=rc["api_channels"],
                ai_image_api_key=rc["ai_image_api_key"],
                allow_ai_call=(allow_ai_call and idx == 0),
                weather_badge=item_weather_badge,
                art_meta_out=art_meta_this,
            )
            if idx == 0 and art_meta_this:
                last_art_meta = dict(art_meta_this)
            preview_rgb = indexed_to_preview_rgb(indexed_img, palette_mode=target_palette)
            bin_data = pack_e6_4bpp(indexed_img)

            bin_path = orient_dir / f"photo_{idx}.bin"
            png_path = orient_dir / f"photo_{idx}.png"
            _atomic_write_bytes(bin_path, bin_data)
            tmp_png = png_path.with_suffix(".png.tmp")
            preview_rgb.save(tmp_png, format="PNG")
            os.replace(tmp_png, png_path)

            sha = hashlib.sha256(bin_data).hexdigest()
            meta_photos[idx]["files"][orient] = {
                "bin": f"{orient}/photo_{idx}.bin",
                "png": f"{orient}/photo_{idx}.png",
                "size": len(bin_data),
                "sha256": sha,
            }
            if art_meta_this:
                meta_photos[idx]["art"] = art_meta_this
            print(f"[OK-73e][{orient}] photo_{idx}: {chosen['date']} | sha256={sha[:12]} | {len(bin_data)}B")

        # 清理超出本次数量上限的旧索引文件，避免残留旧图误读
        for stale in orient_dir.glob("photo_*.*"):
            stem = stale.stem
            if stem.startswith("photo_"):
                try:
                    if int(stem[6:]) >= len(photos):
                        stale.unlink(missing_ok=True)
                except ValueError:
                    pass

        first_bin = orient_dir / "photo_0.bin"
        first_png = orient_dir / "photo_0.png"
        if first_bin.exists():
            _atomic_write_bytes(orient_dir / "latest.bin", first_bin.read_bytes())
        if first_png.exists():
            _atomic_write_bytes(orient_dir / "preview.png", first_png.read_bytes())

    meta: Dict[str, Any] = {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "target_date": target_date.isoformat(),
        "default_orientation": rc["default_orientation"],
        "orientations": target_orientations,
        "palette_mode": target_palette,
        "text_render_mode": target_text_mode,
        "creative": {
            "display_source": target_creative["display_source"],
            "framing_mode": target_creative["framing_mode"],
            "painting_genre": target_creative["painting_genre"],
            "painting_enhance": target_creative["painting_enhance"],
            "art_style": target_creative["art_style"],
            "art_engine": target_creative["art_engine"],
            "art_intensity": target_creative["art_intensity"],
            "art_result": last_art_meta,
            "weather_enabled": bool(target_creative["weather_enabled"]),
            "weather_city": target_creative["weather_city"],
            "weather_badge": weather_badge,
            "weather_summary": info.get("weather_summary", ""),
        },
        "count": len(photos),
        "selection_info": info,
        "photos": meta_photos,
    }
    meta_path = target_out_base / "meta.json"
    _atomic_write_bytes(meta_path, json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))
    print(f"[OK-73e] 已写入元数据: {meta_path}")
    return meta


def compute_photo_id(path_str: str) -> str:
    """为照片路径生成稳定短 ID（不向客户端暴露服务端原始文件系统路径）。"""
    return hashlib.sha256(str(path_str).encode("utf-8")).hexdigest()[:12]


def load_library_rows(db_path: Path) -> List[Dict[str, Any]]:
    """加载数据库中全部已分析且本地文件存在的照片（用于全库随机抽片，不限制必须有 EXIF 日期）。"""
    if not db_path.exists():
        raise FileNotFoundError(f"找不到数据库文件: {db_path}")

    conn = sqlite3.connect(db_path)
    cols = _get_table_columns(conn, "photo_scores")
    cap_expr = "caption" if "caption" in cols else "NULL"
    type_expr = "type" if "type" in cols else "NULL"
    beauty_expr = "beauty_score" if "beauty_score" in cols else "NULL"

    c = conn.cursor()
    rows = c.execute(
        f"""
        SELECT path,
               exif_json,
               side_caption,
               memory_score,
               exif_gps_lat,
               exif_gps_lon,
               exif_city,
               {cap_expr},
               {type_expr},
               {beauty_expr}
        FROM photo_scores
        WHERE path IS NOT NULL AND path != ''
        """
    ).fetchall()
    conn.close()

    items: List[Dict[str, Any]] = []
    for path, exif_json, side_caption, memory_score, gps_lat, gps_lon, exif_city, caption, ptype, beauty_score in rows:
        path_str = str(path)
        if "screenshot" in path_str.lower():
            continue
        if not Path(path_str).is_file():
            continue
        date_str = extract_date_from_exif(exif_json)
        md = ""
        if date_str:
            try:
                _, m, d = map(int, date_str.split("-"))
                md = f"{m:02d}-{d:02d}"
            except Exception:
                md = ""
        items.append(
            {
                "photo_id": compute_photo_id(path_str),
                "path": path_str,
                "date": date_str,
                "md": md,
                "side": side_caption or "",
                "caption": caption or "",
                "type": ptype or "",
                "memory": float(memory_score) if memory_score is not None else -1.0,
                "beauty": float(beauty_score) if beauty_score is not None else -1.0,
                "lat": gps_lat,
                "lon": gps_lon,
                "city": exif_city or "",
            }
        )
    return items


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def render_random_photo_on_demand(
    exclude_ids: Optional[Sequence[str]] = None,
    orientations: Optional[Sequence[str]] = None,
    palette_mode: Optional[str] = None,
    db_path: Optional[Path] = None,
    output_root: Optional[Path] = None,
    font_path: Optional[Path] = None,
    rng: Optional[random.Random] = None,
    text_mode: Optional[str] = None,
    text_threshold: Optional[int] = None,
    supersample_scale: Optional[int] = None,
    typography: Optional[TypographyConfig] = None,
    creative_settings: Optional[Dict[str, Any]] = None,
    allow_ai_call: bool = True,
) -> Dict[str, Any]:
    """从全库随机抽取一张未重复照片，实时渲染横/竖双方向 E6 产物到 73e/<orient>/random.{bin,png}。"""
    rc = get_runtime_config()
    target_orientations = list(orientations) if orientations else rc["render_orientations"]
    target_palette = palette_mode or rc["palette_mode"]
    target_db = db_path or rc["db_path"]
    target_out_root = output_root or rc["bin_output_dir"]
    target_out_base = target_out_root / "73e"
    target_font = font_path if font_path is not None else rc["font_path"]
    target_text_mode = text_mode or rc["text_render_mode"]
    target_text_threshold = text_threshold if text_threshold is not None else rc["text_threshold"]
    target_ss = supersample_scale if supersample_scale is not None else rc["text_supersample_scale"]
    target_typo = typography if typography is not None else (
        rc["typography"]
        if (rc["text_render_mode"] != "legacy" or rc.get("ui_typography_active") or getattr(cfg, "E6_TYPOGRAPHY", None))
        else None
    )
    target_creative = (
        normalize_creative_settings(creative_settings)
        if creative_settings is not None
        else rc["creative_settings"]
    )
    art_cache_dir = target_out_root.parent / "art_cache"
    weather_cache_path = target_out_root.parent / "weather_cache.json"
    tr = TextRenderer(FontRegistry(rc["font_dirs"]))
    r = rng if rng is not None else random.Random()

    items = load_library_rows(target_db)
    if not items:
        raise RuntimeError("数据库中没有可用的已分析照片")

    exclude_list = [str(x).strip() for x in (exclude_ids or []) if str(x).strip()]
    exclude_set = set(exclude_list)

    candidates = [it for it in items if it["photo_id"] not in exclude_set]
    if not candidates:
        # 全部看了一轮后，至少避开刚刚上一张（若全库超过 1 张）
        last_id = exclude_list[-1] if exclude_list else ""
        candidates = [it for it in items if it["photo_id"] != last_id] or items

    chosen = r.choice(candidates)
    target_out_base.mkdir(parents=True, exist_ok=True)

    weather_badge = ""
    if target_creative.get("weather_enabled") and target_creative.get("weather_show_badge", True):
        snap = fetch_weather_snapshot(
            city=str(target_creative.get("weather_city") or "上海"),
            cache_path=weather_cache_path,
            timeout=4.0,
        )
        if snap:
            weather_badge = str(snap.get("badge") or "")

    files_meta: Dict[str, Any] = {}
    art_meta_last: Dict[str, Any] = {}
    for orient in target_orientations:
        if orient not in VALID_ORIENTATIONS:
            continue
        orient_dir = target_out_base / orient
        orient_dir.mkdir(parents=True, exist_ok=True)

        art_meta_this: Dict[str, Any] = {}
        indexed_img = render_e6_indexed(
            chosen,
            orientation=orient,
            palette_mode=target_palette,
            font_path=target_font,
            saturation=rc["saturation"],
            contrast=rc["contrast"],
            sharpness=rc["sharpness"],
            crop_mode=rc["crop_mode"],
            text_threshold=target_text_threshold,
            text_mode=target_text_mode,
            supersample_scale=target_ss,
            typography=target_typo,
            text_renderer=tr,
            creative_settings=target_creative,
            art_cache_dir=art_cache_dir,
            api_channels=rc["api_channels"],
            ai_image_api_key=rc["ai_image_api_key"],
            allow_ai_call=allow_ai_call,
            weather_badge=weather_badge,
            art_meta_out=art_meta_this,
        )
        if art_meta_this:
            art_meta_last = dict(art_meta_this)
        preview_rgb = indexed_to_preview_rgb(indexed_img, palette_mode=target_palette)
        bin_data = pack_e6_4bpp(indexed_img)

        bin_path = orient_dir / "random.bin"
        png_path = orient_dir / "random.png"
        _atomic_write_bytes(bin_path, bin_data)
        tmp_png = png_path.with_suffix(".png.tmp")
        preview_rgb.save(tmp_png, format="PNG")
        os.replace(tmp_png, png_path)

        sha = hashlib.sha256(bin_data).hexdigest()
        files_meta[orient] = {
            "bin": f"{orient}/random.bin",
            "png": f"{orient}/random.png",
            "size": len(bin_data),
            "sha256": sha,
        }

    meta: Dict[str, Any] = {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "mode": "random",
        "photo_id": chosen["photo_id"],
        "date": chosen["date"],
        "md": chosen["md"],
        "memory": chosen["memory"],
        "city": chosen.get("city", ""),
        "side": chosen.get("side", ""),
        "total_library": len(items),
        "orientations": target_orientations,
        "palette_mode": target_palette,
        "text_render_mode": target_text_mode,
        "art": art_meta_last,
        "weather_badge": weather_badge,
        "files": files_meta,
    }
    meta_path = target_out_base / "random_meta.json"
    _atomic_write_bytes(meta_path, json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))
    return meta


def render_random_painting_on_demand(
    exclude_ids: Optional[Sequence[str]] = None,
    orientations: Optional[Sequence[str]] = None,
    preferred_orientation: Optional[str] = None,
    genre: Optional[str] = None,
    palette_mode: Optional[str] = None,
    output_root: Optional[Path] = None,
    paintings_cache_dir: Optional[Path] = None,
    font_path: Optional[Path] = None,
    rng: Optional[random.Random] = None,
    text_mode: Optional[str] = None,
    text_threshold: Optional[int] = None,
    supersample_scale: Optional[int] = None,
    typography: Optional[TypographyConfig] = None,
    creative_settings: Optional[Dict[str, Any]] = None,
    allow_download: bool = True,
) -> Dict[str, Any]:
    """
    从世界油画馆藏中按当前屏幕方向优先挑选一幅未重复油画（按需联网拉取并本地缓存），
    实时渲染横/竖双方向 E6 产物到 73e/<orient>/random.{bin,png} 与 73e/random_meta.json。
    """
    rc = get_runtime_config()
    target_orientations = list(orientations) if orientations else rc["render_orientations"]
    target_palette = palette_mode or rc["palette_mode"]
    target_out_root = output_root or rc["bin_output_dir"]
    target_out_base = target_out_root / "73e"
    target_paintings_cache = (
        paintings_cache_dir
        if paintings_cache_dir is not None
        else (target_out_root.parent / "paintings_cache" if output_root is not None else rc["paintings_cache_dir"])
    )
    target_font = font_path if font_path is not None else rc["font_path"]
    target_text_mode = text_mode or rc["text_render_mode"]
    target_text_threshold = text_threshold if text_threshold is not None else rc["text_threshold"]
    target_ss = supersample_scale if supersample_scale is not None else rc["text_supersample_scale"]
    target_typo = typography if typography is not None else (
        rc["typography"]
        if (rc["text_render_mode"] != "legacy" or rc.get("ui_typography_active") or getattr(cfg, "E6_TYPOGRAPHY", None))
        else None
    )
    target_creative = (
        normalize_creative_settings(creative_settings)
        if creative_settings is not None
        else dict(rc["creative_settings"])
    )
    target_genre = str(genre or target_creative.get("painting_genre") or "all").strip().lower()
    pref_orient = (
        preferred_orientation
        if preferred_orientation in VALID_ORIENTATIONS
        else (target_orientations[0] if target_orientations else rc["default_orientation"])
    )

    tr = TextRenderer(FontRegistry(rc["font_dirs"]))
    r = rng if rng is not None else random.Random()

    picks = pick_paintings_for_display(
        cache_dir=target_paintings_cache,
        count=1,
        orientation=pref_orient,
        genre=target_genre,
        exclude_ids=exclude_ids,
        rng=r,
        allow_download=allow_download,
    )
    if not picks:
        raise RuntimeError("暂无可用世界油画：本地尚未缓存且无法连接博物馆图库，请检查 Unraid 代理网络或先执行「缓存名画库」。")

    chosen = picks[0]
    target_out_base.mkdir(parents=True, exist_ok=True)

    files_meta: Dict[str, Any] = {}
    art_meta_last: Dict[str, Any] = {}
    for orient in target_orientations:
        if orient not in VALID_ORIENTATIONS:
            continue
        orient_dir = target_out_base / orient
        orient_dir.mkdir(parents=True, exist_ok=True)

        art_meta_this: Dict[str, Any] = {}
        indexed_img = render_e6_indexed(
            chosen,
            orientation=orient,
            palette_mode=target_palette,
            font_path=target_font,
            saturation=rc["saturation"],
            contrast=rc["contrast"],
            sharpness=rc["sharpness"],
            crop_mode=rc["crop_mode"],
            text_threshold=target_text_threshold,
            text_mode=target_text_mode,
            supersample_scale=target_ss,
            typography=target_typo,
            text_renderer=tr,
            creative_settings=target_creative,
            allow_ai_call=False,
            weather_badge="",
            art_meta_out=art_meta_this,
        )
        if art_meta_this:
            art_meta_last = dict(art_meta_this)
        preview_rgb = indexed_to_preview_rgb(indexed_img, palette_mode=target_palette)
        bin_data = pack_e6_4bpp(indexed_img)

        bin_path = orient_dir / "random.bin"
        png_path = orient_dir / "random.png"
        _atomic_write_bytes(bin_path, bin_data)
        tmp_png = png_path.with_suffix(".png.tmp")
        preview_rgb.save(tmp_png, format="PNG")
        os.replace(tmp_png, png_path)

        sha = hashlib.sha256(bin_data).hexdigest()
        files_meta[orient] = {
            "bin": f"{orient}/random.bin",
            "png": f"{orient}/random.png",
            "size": len(bin_data),
            "sha256": sha,
        }

    meta: Dict[str, Any] = {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "mode": "painting",
        "is_painting": True,
        "liked": bool(chosen.get("liked")),
        "photo_id": chosen["photo_id"],
        "painting_id": chosen.get("painting_id", ""),
        "title_zh": chosen.get("title_zh", ""),
        "artist_zh": chosen.get("artist_zh", ""),
        "year": chosen.get("year", ""),
        "museum_zh": chosen.get("museum_zh", ""),
        "genre": chosen.get("genre", ""),
        "date": chosen["date"],
        "md": "",
        "memory": chosen["memory"],
        "city": chosen.get("city", ""),
        "side": chosen.get("side", ""),
        "orientations": target_orientations,
        "palette_mode": target_palette,
        "text_render_mode": target_text_mode,
        "art": art_meta_last,
        "weather_badge": "",
        "files": files_meta,
    }
    meta_path = target_out_base / "random_meta.json"
    _atomic_write_bytes(meta_path, json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))
    return meta


def render_specific_painting_on_demand(
    painting_id: str,
    orientations: Optional[Sequence[str]] = None,
    palette_mode: Optional[str] = None,
    output_root: Optional[Path] = None,
    paintings_cache_dir: Optional[Path] = None,
    font_path: Optional[Path] = None,
    text_mode: Optional[str] = None,
    text_threshold: Optional[int] = None,
    supersample_scale: Optional[int] = None,
    typography: Optional[TypographyConfig] = None,
    creative_settings: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """按指定 painting_id 立即渲染横/竖双方向 E6 产物到 73e/<orient>/random.{bin,png} 与 random_meta.json。"""
    from oil_painting_gallery import (
        ensure_painting_downloaded,
        load_painting_catalog,
        painting_entry_to_render_item,
    )

    rc = get_runtime_config()
    target_orientations = list(orientations) if orientations else rc["render_orientations"]
    target_palette = palette_mode or rc["palette_mode"]
    target_out_root = output_root or rc["bin_output_dir"]
    target_out_base = target_out_root / "73e"
    target_paintings_cache = (
        paintings_cache_dir
        if paintings_cache_dir is not None
        else (target_out_root.parent / "paintings_cache" if output_root is not None else rc["paintings_cache_dir"])
    )
    target_font = font_path if font_path is not None else rc["font_path"]
    target_text_mode = text_mode or rc["text_render_mode"]
    target_text_threshold = text_threshold if text_threshold is not None else rc["text_threshold"]
    target_ss = supersample_scale if supersample_scale is not None else rc["text_supersample_scale"]
    target_typo = typography if typography is not None else (
        rc["typography"]
        if (rc["text_render_mode"] != "legacy" or rc.get("ui_typography_active") or getattr(cfg, "E6_TYPOGRAPHY", None))
        else None
    )
    target_creative = (
        normalize_creative_settings(creative_settings)
        if creative_settings is not None
        else dict(rc["creative_settings"])
    )

    pid_clean = str(painting_id or "").strip()
    if pid_clean.startswith("oil_"):
        pid_clean = pid_clean[4:]

    catalog = load_painting_catalog(target_paintings_cache)
    entry = next((e for e in catalog if e["id"] == pid_clean), None)
    if entry is None:
        raise RuntimeError(f"未找到指定油画：{pid_clean}（可能已被删除）")

    local_path = Path(entry["local_path"])
    if not local_path.is_file():
        p, err = ensure_painting_downloaded(entry, cache_dir=target_paintings_cache)
        if p is None:
            raise RuntimeError(f"下载油画失败：{err}")
        local_path = p

    chosen = painting_entry_to_render_item(entry, local_path)
    tr = TextRenderer(FontRegistry(rc["font_dirs"]))
    target_out_base.mkdir(parents=True, exist_ok=True)

    files_meta: Dict[str, Any] = {}
    art_meta_last: Dict[str, Any] = {}
    for orient in target_orientations:
        if orient not in VALID_ORIENTATIONS:
            continue
        orient_dir = target_out_base / orient
        orient_dir.mkdir(parents=True, exist_ok=True)

        art_meta_this: Dict[str, Any] = {}
        indexed_img = render_e6_indexed(
            chosen,
            orientation=orient,
            palette_mode=target_palette,
            font_path=target_font,
            saturation=rc["saturation"],
            contrast=rc["contrast"],
            sharpness=rc["sharpness"],
            crop_mode=rc["crop_mode"],
            text_threshold=target_text_threshold,
            text_mode=target_text_mode,
            supersample_scale=target_ss,
            typography=target_typo,
            text_renderer=tr,
            creative_settings=target_creative,
            allow_ai_call=False,
            weather_badge="",
            art_meta_out=art_meta_this,
        )
        if art_meta_this:
            art_meta_last = dict(art_meta_this)
        preview_rgb = indexed_to_preview_rgb(indexed_img, palette_mode=target_palette)
        bin_data = pack_e6_4bpp(indexed_img)

        bin_path = orient_dir / "random.bin"
        png_path = orient_dir / "random.png"
        _atomic_write_bytes(bin_path, bin_data)
        tmp_png = png_path.with_suffix(".png.tmp")
        preview_rgb.save(tmp_png, format="PNG")
        os.replace(tmp_png, png_path)

        sha = hashlib.sha256(bin_data).hexdigest()
        files_meta[orient] = {
            "bin": f"{orient}/random.bin",
            "png": f"{orient}/random.png",
            "size": len(bin_data),
            "sha256": sha,
        }

    meta: Dict[str, Any] = {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "mode": "painting",
        "is_painting": True,
        "liked": bool(chosen.get("liked")),
        "photo_id": chosen["photo_id"],
        "painting_id": chosen.get("painting_id", ""),
        "title_zh": chosen.get("title_zh", ""),
        "artist_zh": chosen.get("artist_zh", ""),
        "year": chosen.get("year", ""),
        "museum_zh": chosen.get("museum_zh", ""),
        "genre": chosen.get("genre", ""),
        "date": chosen["date"],
        "md": "",
        "memory": chosen["memory"],
        "city": chosen.get("city", ""),
        "side": chosen.get("side", ""),
        "orientations": target_orientations,
        "palette_mode": target_palette,
        "text_render_mode": target_text_mode,
        "art": art_meta_last,
        "weather_badge": "",
        "files": files_meta,
    }
    meta_path = target_out_base / "random_meta.json"
    _atomic_write_bytes(meta_path, json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))
    return meta


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="InkTime 7.3 寸 E6 六色墨水屏每日渲染脚本")
    parser.add_argument(
        "--orientation",
        choices=("landscape", "portrait", "both"),
        default=None,
        help="渲染方向：landscape(800x480)、portrait(480x800) 或 both（默认读取 config.py）",
    )
    parser.add_argument(
        "--date",
        default=None,
        help="指定渲染日期 YYYY-MM-DD（默认今天）",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=None,
        help="挑选照片数量（默认读取 config.py 的 DAILY_PHOTO_QUANTITY）",
    )
    parser.add_argument(
        "--palette",
        choices=("calibrated", "standard"),
        default=None,
        help="E6 色板模式：calibrated 或 standard",
    )
    parser.add_argument(
        "--text-mode",
        choices=VALID_TEXT_MODES,
        default=None,
        help="文字渲染模式：legacy | pillow_mono | freetype_mono | supersample | bitmap",
    )
    parser.add_argument(
        "--text-threshold",
        type=int,
        default=None,
        help="文字二值化阈值（仅 legacy / supersample 生效，如 110..185）",
    )
    parser.add_argument(
        "--supersample-scale",
        type=int,
        choices=VALID_SUPERSAMPLE_SCALES,
        default=None,
        help="supersample 超采样倍率：2 | 4 | 8",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    today = dt.date.fromisoformat(args.date) if args.date else dt.date.today()
    if args.orientation == "both":
        orientations: Optional[Sequence[str]] = ("landscape", "portrait")
    elif args.orientation in VALID_ORIENTATIONS:
        orientations = (args.orientation,)
    else:
        orientations = None

    render_daily_batch(
        today=today,
        orientations=orientations,
        count=args.count,
        palette_mode=args.palette,
        text_mode=args.text_mode,
        text_threshold=args.text_threshold,
        supersample_scale=args.supersample_scale,
    )


if __name__ == "__main__":
    main()
