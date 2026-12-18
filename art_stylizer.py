#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
InkTime Spectra 6 E6 艺术风格重绘引擎 & 创意配置管理：
- 纯 Pillow 零额外依赖的本地 Spectra 6 专属艺术滤镜（1 秒出图、零成本、离线可用）：
  1. 孔版印刷（Risograph）：专色分版（红/蓝/黄/墨黑）+ 有序半色调网点 + 经典错版套印 + 叠印混色
  2. 浮世绘版画（Ukiyo-e）：边缘保真木版平涂色块 + 矿物颜料配色（精准契合 E6 六色）+ 墨版勾边 + 可选朱红方印
  3. 复古波普漫画（Pop Comic）：高对比平涂 + 粗墨线描边 + 阴影网点
- 可选 AI 深度重绘（Gemini 原生图生图 / 兼容接口）：
  - 针对 Spectra 6 调优的 Prompt（大色块、强对比、少灰雾渐变）
  - 本地永久磁盘缓存（/data/art_cache/）+ 每日调用上限防误刷
  - API 未开通计费/离线/超限时自动无缝降级到本地风格引擎，并给出清晰中文提示
- 统一管理 /data/creative_settings.json（免重启 Docker 实时生效）
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import io
import json
import math
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import requests
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageOps


# ========== 产品化预设与配置 Schema ==========

UI_ART_STYLES: Tuple[Dict[str, str], ...] = (
    {
        "id": "none",
        "label": "关闭（保持原图）",
        "desc": "直接展示原始照片，仅做 E6 六色抖动优化。",
    },
    {
        "id": "risograph",
        "label": "孔版印刷（Risograph）",
        "desc": "独立出版物风格：红/蓝/黄/黑专色半色调网点 + 轻微错版套印，在六色墨水屏上极其出片。",
    },
    {
        "id": "ukiyoe",
        "label": "浮世绘版画（Ukiyo-e）",
        "desc": "木刻版画质感：靛蓝/朱红/赭黄/松绿矿物平涂色块 + 墨线勾边 + 朱红落款小印。",
    },
    {
        "id": "pop_comic",
        "label": "复古波普漫画",
        "desc": "高对比度漫画描边 + 饱和大色块 + 阴影网点，适合人物、街拍与手办展照片。",
    },
)

UI_ART_ENGINES: Tuple[Dict[str, str], ...] = (
    {
        "id": "local",
        "label": "本地极速艺术引擎（免费·离线）",
        "desc": "纯本地算法 1 秒出图，零 API 费用，断网也能正常渲染。",
    },
    {
        "id": "ai",
        "label": "AI 深度重绘（Gemini 图生图·自动缓存）",
        "desc": "调用 AI 把照片重新绘制为插画/版画并永久缓存；若未开通生图计费或离线，自动降级到本地引擎。",
    },
)

UI_ART_INTENSITIES: Tuple[Dict[str, str], ...] = (
    {"id": "light", "label": "轻度（保留更多原片细节）"},
    {"id": "medium", "label": "标准（推荐平衡）"},
    {"id": "strong", "label": "浓郁（更强版画/印刷冲击力）"},
)

UI_WEATHER_MODES: Tuple[Dict[str, str], ...] = (
    {
        "id": "ai",
        "label": "Gemini AI 深度策展（推荐·免费额度）",
        "desc": "先按天气氛围初筛，再用 Gemini 免费通道挑出最呼应天气的 5 张并写今日选片理由；离线自动回退本地。",
    },
    {
        "id": "local",
        "label": "本地极速氛围匹配（纯离线·0 消耗）",
        "desc": "直接根据照片画面描述、季节与今日天气打分选片，不调用任何 AI 接口。",
    },
)

VALID_ART_STYLES = tuple(item["id"] for item in UI_ART_STYLES)
VALID_ART_ENGINES = tuple(item["id"] for item in UI_ART_ENGINES)
VALID_ART_INTENSITIES = tuple(item["id"] for item in UI_ART_INTENSITIES)

DEFAULT_CREATIVE_SETTINGS: Dict[str, Any] = {
    "display_source": "photos",
    "framing_mode": "portrait_contain",
    "painting_genre": "all",
    "painting_enhance": "medium",
    "art_style": "none",
    "art_engine": "local",
    "art_intensity": "medium",
    "art_ukiyoe_seal": True,
    "art_ai_model": "gemini-2.5-flash-image",
    "art_ai_daily_limit": 2,
    "weather_enabled": False,
    "weather_city": "上海",
    "weather_ai_rerank": True,
    "weather_show_badge": True,
}


def normalize_creative_settings(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    out = dict(DEFAULT_CREATIVE_SETTINGS)
    if not isinstance(raw, dict):
        return out

    src = str(raw.get("display_source", out["display_source"]) or "photos").strip().lower()
    if src in ("photos", "paintings", "mixed"):
        out["display_source"] = src

    fmode = str(raw.get("framing_mode", out["framing_mode"]) or "portrait_contain").strip().lower()
    if fmode in ("portrait_contain", "contain", "smart_mat", "museum_mat", "smart_cover", "cover"):
        out["framing_mode"] = fmode

    pgenre = str(raw.get("painting_genre", out["painting_genre"]) or "all").strip().lower()
    if pgenre in ("all", "impressionism", "post_impressionism", "landscape", "classical_modern"):
        out["painting_genre"] = pgenre

    penh = str(raw.get("painting_enhance", out["painting_enhance"]) or "medium").strip().lower()
    if penh in VALID_ART_INTENSITIES:
        out["painting_enhance"] = penh

    style = str(raw.get("art_style", out["art_style"]) or "none").strip().lower()
    if style in VALID_ART_STYLES:
        out["art_style"] = style

    engine = str(raw.get("art_engine", out["art_engine"]) or "local").strip().lower()
    if engine in VALID_ART_ENGINES:
        out["art_engine"] = engine

    intensity = str(raw.get("art_intensity", out["art_intensity"]) or "medium").strip().lower()
    if intensity in VALID_ART_INTENSITIES:
        out["art_intensity"] = intensity

    if "art_ukiyoe_seal" in raw:
        out["art_ukiyoe_seal"] = bool(raw["art_ukiyoe_seal"])

    ai_model = str(raw.get("art_ai_model", out["art_ai_model"]) or "").strip()
    if ai_model:
        out["art_ai_model"] = ai_model[:80]

    try:
        limit = int(raw.get("art_ai_daily_limit", out["art_ai_daily_limit"]))
        out["art_ai_daily_limit"] = max(1, min(10, limit))
    except Exception:
        pass

    if "weather_enabled" in raw:
        out["weather_enabled"] = bool(raw["weather_enabled"])

    city = str(raw.get("weather_city", out["weather_city"]) or "").strip()
    out["weather_city"] = city[:40] if city else "上海"

    if "weather_ai_rerank" in raw:
        out["weather_ai_rerank"] = bool(raw["weather_ai_rerank"])
    elif "weather_mode" in raw:
        out["weather_ai_rerank"] = str(raw["weather_mode"]).strip().lower() != "local"

    if "weather_show_badge" in raw:
        out["weather_show_badge"] = bool(raw["weather_show_badge"])

    return out


def load_creative_settings(path: Path) -> Optional[Dict[str, Any]]:
    if not path or not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        return normalize_creative_settings(raw)
    except Exception:
        return None


def save_creative_settings(path: Path, raw: Dict[str, Any]) -> Dict[str, Any]:
    clean = normalize_creative_settings(raw)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return clean


# ========== 纯 Pillow 本地 Spectra 6 专属艺术滤镜 ==========

# 4x4 聚集型半色调阈值矩阵（模拟真实印刷圆形网点，比随机抖动更有胶片/孔版印刷质感）
_HALFTONE_CLUSTER_4X4: Tuple[Tuple[int, ...], ...] = (
    (12, 5, 6, 13),
    (4, 0, 1, 7),
    (11, 3, 2, 8),
    (15, 10, 9, 14),
)

_SCREEN_CACHE: Dict[Tuple[int, int, int, int, int], Image.Image] = {}


def _build_halftone_screen(
    width: int,
    height: int,
    cell: int = 4,
    phase_x: int = 0,
    phase_y: int = 0,
) -> Image.Image:
    """生成铺满 (width, height) 的有序半色调阈值底图（0..255）。"""
    key = (width, height, cell, phase_x % cell, phase_y % cell)
    cached = _SCREEN_CACHE.get(key)
    if cached is not None:
        return cached

    # 构建单个 cell×cell 聚集圆点 tile
    tile = Image.new("L", (cell, cell))
    px = tile.load()
    if cell == 4:
        for y in range(4):
            for x in range(4):
                v = _HALFTONE_CLUSTER_4X4[(y + phase_y) % 4][(x + phase_x) % 4]
                px[x, y] = int((v + 0.5) * 255.0 / 16.0)
    else:
        cx = (cell - 1) / 2.0
        cy = (cell - 1) / 2.0
        max_r = math.hypot(cx, cy) + 1e-6
        for y in range(cell):
            for x in range(cell):
                yy = (y + phase_y) % cell
                xx = (x + phase_x) % cell
                dist = math.hypot(xx - cx, yy - cy) / max_r
                px[x, y] = max(8, min(248, int(dist * 240.0 + 8)))

    # 用几何倍增快速平铺（只需 log2 次 paste，极快）
    screen = tile
    while screen.width < width or screen.height < height:
        nw = min(width, screen.width * 2) if screen.width < width else screen.width
        nh = min(height, screen.height * 2) if screen.height < height else screen.height
        nxt = Image.new("L", (nw, nh))
        nxt.paste(screen, (0, 0))
        if nw > screen.width:
            nxt.paste(screen, (screen.width, 0))
        if nh > screen.height:
            nxt.paste(screen, (0, screen.height))
        if nw > screen.width and nh > screen.height:
            nxt.paste(screen, (screen.width, screen.height))
        screen = nxt

    screen = screen.crop((0, 0, width, height))
    if len(_SCREEN_CACHE) > 24:
        _SCREEN_CACHE.clear()
    _SCREEN_CACHE[key] = screen
    return screen


def _shift_channel(img_l: Image.Image, dx: int, dy: int, fill: int = 0) -> Image.Image:
    if dx == 0 and dy == 0:
        return img_l
    out = Image.new("L", img_l.size, fill)
    out.paste(img_l, (dx, dy))
    return out


def _threshold_with_screen(ink_density: Image.Image, screen: Image.Image, gamma: float = 1.0) -> Image.Image:
    """将油墨浓度图 (0=无墨, 255=满墨) 与半色调网点图比较，生成 0/255 网点掩码。"""
    if abs(gamma - 1.0) > 1e-3:
        lut = [max(0, min(255, int(round(((i / 255.0) ** gamma) * 255.0)))) for i in range(256)]
        ink_density = ink_density.point(lut)
    # 若 ink_density > screen 则落墨 (255)，利用 subtract(ink, screen) > 0 一步完成
    diff = ImageChops.subtract(ink_density, screen)
    return diff.point(lambda p: 255 if p > 0 else 0)


def _apply_ink_plate(
    paper: Image.Image,
    dot_mask: Image.Image,
    ink_rgb: Tuple[int, int, int],
    opacity: float = 0.90,
) -> Image.Image:
    """模拟孔版印刷透明油墨正片叠底（Multiply）套印到纸面上。"""
    # 在无墨区保持 (255,255,255)，落墨区填入带透明度的专色油墨
    r_ink = int(round(255 - (255 - ink_rgb[0]) * opacity))
    g_ink = int(round(255 - (255 - ink_rgb[1]) * opacity))
    b_ink = int(round(255 - (255 - ink_rgb[2]) * opacity))

    plate = Image.new("RGB", paper.size, (255, 255, 255))
    solid = Image.new("RGB", paper.size, (r_ink, g_ink, b_ink))
    plate.paste(solid, mask=dot_mask)
    return ImageChops.multiply(paper, plate)


def apply_risograph_local(img: Image.Image, intensity: str = "medium") -> Image.Image:
    """
    孔版印刷（Risograph）本地风格引擎：
    - 专色分版：钴蓝 + 荧光朱红 + 太阳黄 + 炭黑骨架版（天然匹配 Spectra 6 六色颜料）
    - 聚集型半色调网点 + 经典错版套印（Misregistration）+ 正片叠底混色
    """
    src = img.convert("RGB")
    w, h = src.size

    if intensity == "light":
        shift_px, cell, sat_boost, contrast_boost, ink_op = 1, 4, 1.25, 1.12, 0.86
    elif intensity == "strong":
        shift_px, cell, sat_boost, contrast_boost, ink_op = 3, 5, 1.55, 1.28, 0.96
    else:
        shift_px, cell, sat_boost, contrast_boost, ink_op = 2, 4, 1.40, 1.20, 0.92

    # 预处理：适度提升反差与饱和，让专色分离更干脆
    prep = ImageEnhance.Contrast(src).enhance(contrast_boost)
    prep = ImageEnhance.Color(prep).enhance(sat_boost)
    prep = ImageOps.autocontrast(prep, cutoff=1)

    r_ch, g_ch, b_ch = prep.split()
    gray = prep.convert("L")

    # CMYK 启发式专色分版：
    # - 蓝版（Cyan/Blue）：吸收红光，同时提取冷色调与暗部结构
    cyan_raw = ImageOps.invert(r_ch)
    # - 红版（Fluorescent Red）：吸收绿光，突出暖红/花卉/建筑暖色
    magenta_raw = ImageOps.invert(g_ch)
    # - 黄版（Sunflower Yellow）：吸收蓝光，突出阳光与亮部绿叶（黄+蓝叠印出孔版绿）
    yellow_raw = ImageOps.invert(b_ch)

    # 黑色骨架版（仅在较暗区域和结构边缘落墨，保持主体锐利不糊）
    key_raw = ImageOps.invert(gray).point(lambda p: 0 if p < 155 else min(255, int((p - 155) * 2.5)))

    # 轻微底色去除（UCR），避免三色全满叠成泥泞脏黑，保留孔版印刷的通透留白感
    min_cmy = ImageChops.darker(ImageChops.darker(cyan_raw, magenta_raw), yellow_raw)
    ucr = min_cmy.point(lambda p: int(p * 0.42))
    blue_ink = ImageChops.subtract(cyan_raw, ucr)
    red_ink = ImageChops.subtract(magenta_raw, ucr)
    yellow_ink = ImageChops.subtract(yellow_raw, ucr)

    # 为各色版施加不同相位半色调网点 + 标志性错版位移
    scr_b = _build_halftone_screen(w, h, cell=cell, phase_x=0, phase_y=0)
    scr_r = _build_halftone_screen(w, h, cell=cell, phase_x=2, phase_y=1)
    scr_y = _build_halftone_screen(w, h, cell=cell, phase_x=1, phase_y=3)
    scr_k = _build_halftone_screen(w, h, cell=cell, phase_x=3, phase_y=2)

    mask_y = _threshold_with_screen(_shift_channel(yellow_ink, 0, shift_px), scr_y, gamma=1.15)
    mask_r = _threshold_with_screen(_shift_channel(red_ink, -shift_px, -shift_px), scr_r, gamma=1.08)
    mask_b = _threshold_with_screen(_shift_channel(blue_ink, shift_px, 0), scr_b, gamma=1.02)
    mask_k = _threshold_with_screen(key_raw, scr_k, gamma=1.0)

    # 温暖和纸/道林纸底色
    paper = Image.new("RGB", (w, h), (252, 250, 242))
    # 由浅到深叠印：黄 -> 红 -> 蓝 -> 炭黑
    paper = _apply_ink_plate(paper, mask_y, (248, 212, 24), opacity=ink_op)
    paper = _apply_ink_plate(paper, mask_r, (232, 46, 42), opacity=ink_op)
    paper = _apply_ink_plate(paper, mask_b, (24, 82, 206), opacity=ink_op)
    paper = _apply_ink_plate(paper, mask_k, (22, 22, 26), opacity=0.92)

    # 极细微纸面边框留白（3px 印刷裁切感，避免贴边错版露白不齐）
    draw = ImageDraw.Draw(paper)
    draw.rectangle([0, 0, w - 1, h - 1], outline=(252, 250, 242), width=max(1, shift_px))
    return paper


def _extract_ink_edges(gray: Image.Image, threshold: int = 58, thicken: bool = False) -> Image.Image:
    """使用 Sobel 水平+垂直卷积核提取干净的结构墨线（返回 0/255 掩码，255 为墨线）。"""
    smooth = gray.filter(ImageFilter.GaussianBlur(radius=1.0))
    gx = smooth.filter(
        ImageFilter.Kernel(
            (3, 3),
            (-1, 0, 1, -2, 0, 2, -1, 0, 1),
            scale=1,
            offset=0,
        )
    )
    gx_neg = smooth.filter(
        ImageFilter.Kernel(
            (3, 3),
            (1, 0, -1, 2, 0, -2, 1, 0, -1),
            scale=1,
            offset=0,
        )
    )
    gy = smooth.filter(
        ImageFilter.Kernel(
            (3, 3),
            (-1, -2, -1, 0, 0, 0, 1, 2, 1),
            scale=1,
            offset=0,
        )
    )
    gy_neg = smooth.filter(
        ImageFilter.Kernel(
            (3, 3),
            (1, 2, 1, 0, 0, 0, -1, -2, -1),
            scale=1,
            offset=0,
        )
    )
    mag_x = ImageChops.lighter(gx, gx_neg)
    mag_y = ImageChops.lighter(gy, gy_neg)
    edges = ImageChops.lighter(mag_x, mag_y)

    # 抑制细碎纹理噪点
    edges = edges.filter(ImageFilter.MedianFilter(size=3))
    mask = edges.point(lambda p: 255 if p >= threshold else 0)
    if thicken:
        mask = mask.filter(ImageFilter.MaxFilter(size=3))
    return mask


def _draw_ukiyoe_red_seal(img: Image.Image) -> None:
    """在浮世绘右下角绘制一枚精致的朱红方印（纯像素级绘制，适配 Spectra 6 红色颜料）。"""
    w, h = img.size
    seal_size = 26
    margin = 14
    x0 = w - margin - seal_size
    y0 = h - margin - seal_size
    if x0 < 4 or y0 < 4:
        return

    draw = ImageDraw.Draw(img)
    vermilion = (212, 36, 28)
    paper = (250, 245, 232)

    # 外框朱红底 + 传统金石篆刻感几何纹样（不依赖外部字体，绝不缺字）
    draw.rectangle([x0, y0, x0 + seal_size - 1, y0 + seal_size - 1], fill=vermilion)
    draw.rectangle([x0 + 2, y0 + 2, x0 + seal_size - 3, y0 + seal_size - 3], outline=paper, width=1)

    # 内部抽象「墨時」双栏印纹
    mid_x = x0 + seal_size // 2
    draw.line([(mid_x, y0 + 4), (mid_x, y0 + seal_size - 5)], fill=paper, width=1)
    # 左栏（日/時 意象）
    draw.rectangle([x0 + 5, y0 + 6, mid_x - 3, y0 + 13], outline=paper, width=1)
    draw.line([(x0 + 5, y0 + 10), (mid_x - 3, y0 + 10)], fill=paper, width=1)
    draw.line([(x0 + 5, y0 + 17), (mid_x - 3, y0 + 17)], fill=paper, width=1)
    draw.line([(x0 + 8, y0 + 15), (x0 + 8, y0 + 21)], fill=paper, width=1)
    # 右栏（墨 意象）
    draw.rectangle([mid_x + 3, y0 + 6, x0 + seal_size - 6, y0 + 12], outline=paper, width=1)
    draw.line([(mid_x + 3, y0 + 15), (x0 + seal_size - 6, y0 + 15)], fill=paper, width=1)
    draw.line([(mid_x + 6, y0 + 12), (mid_x + 6, y0 + 20)], fill=paper, width=1)
    draw.line([(mid_x + 3, y0 + 20), (x0 + seal_size - 6, y0 + 20)], fill=paper, width=1)


def _build_fixed_palette(colors: Sequence[Tuple[int, int, int]]) -> Image.Image:
    pal = Image.new("P", (1, 1))
    flat: List[int] = []
    for r, g, b in colors:
        flat.extend([int(r), int(g), int(b)])
    flat.extend([0] * (768 - len(flat)))
    pal.putpalette(flat)
    return pal


def _rgb_to_hsv_deg(r: int, g: int, b: int) -> Tuple[float, float, float]:
    """返回 (H in 0..360, S in 0..1, V in 0..1)。"""
    rf, gf, bf = r / 255.0, g / 255.0, b / 255.0
    mx = max(rf, gf, bf)
    mn = min(rf, gf, bf)
    diff = mx - mn
    v = mx
    s = 0.0 if mx <= 1e-6 else diff / mx
    if diff <= 1e-6:
        h = 0.0
    elif mx == rf:
        h = (60.0 * ((gf - bf) / diff) + 360.0) % 360.0
    elif mx == gf:
        h = 60.0 * ((bf - rf) / diff) + 120.0
    else:
        h = 60.0 * ((rf - gf) / diff) + 240.0
    return h, s, v


def _map_color_ukiyoe(r: int, g: int, b: int, intensity: str = "medium") -> Tuple[int, int, int]:
    """
    将区域主色按浮世绘版画（北斋/广重）美学映射到与 Spectra 6 高度契合的矿物颜料：
    - 中性浅灰/米白 -> 温暖和纸白 / 浅赭米，绝不变成刺眼纯红
    - 中性阴影 -> 经典北斋靛蓝/缥蓝（Bokashi 渐变感）
    - 仅真正偏红/洋红的高饱和区域才使用朱红
    """
    h, s, v = _rgb_to_hsv_deg(r, g, b)
    sat_gate = 0.22 if intensity == "strong" else (0.28 if intensity == "medium" else 0.32)

    if v < 0.22:
        return (22, 24, 30)  # 墨黑
    if v < 0.34 and s < 0.35:
        return (28, 56, 118)  # 深靛蓝暗部

    if s < sat_gate:
        if v >= 0.74:
            return (248, 244, 232)  # 和纸白
        if v >= 0.56:
            # 偏暖墙面/木纹 -> 浅和纸米黄；偏冷灰 -> 浅缥蓝
            if r >= b + 6:
                return (238, 224, 182)
            return (188, 208, 228)
        if v >= 0.38:
            if r >= b + 14:
                return (212, 182, 112)  # 浅枯茶/赭黄
            return (116, 158, 206)      # 缥蓝影调
        return (36, 74, 142)            # 北斋靛蓝

    # 彩色区域按色相精准归类到浮世绘矿物颜料
    if h < 16.0 or h >= 335.0:
        return (216, 46, 36) if v >= 0.42 else (142, 32, 32)  # 朱红 / 绛红
    if h < 42.0:
        if v >= 0.68:
            return (240, 204, 88)       # 明赭黄
        if s >= 0.52 and h < 26.0:
            return (218, 72, 42)        # 丹橘
        return (224, 172, 66)           # 暖赭黄
    if h < 72.0:
        return (244, 212, 56) if v >= 0.50 else (188, 158, 52)  # 葵黄
    if h < 162.0:
        return (122, 188, 120) if v >= 0.68 else (44, 134, 72)  # 若草绿 / 松绿
    if h < 252.0:
        return (118, 174, 220) if v >= 0.65 else (26, 74, 162)  # 广重天蓝 / 北斋普鲁士蓝
    # 紫/藤色（如春日紫花）-> 浮世绘藤蓝紫
    return (138, 152, 214) if v >= 0.62 else (62, 74, 156)


def _remap_quantized_palette(
    work: Image.Image,
    num_colors: int,
    mapper,
) -> Image.Image:
    """用 MedianCut 聚类为 num_colors 个干净色块，再对调色板逐项做美学重映射（毫秒级）。"""
    q = work.quantize(colors=num_colors, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    raw_pal = q.getpalette() or []
    new_pal = list(raw_pal)
    for i in range(num_colors):
        idx = i * 3
        if idx + 2 >= len(raw_pal):
            break
        nr, ng, nb = mapper(raw_pal[idx], raw_pal[idx + 1], raw_pal[idx + 2])
        new_pal[idx] = nr
        new_pal[idx + 1] = ng
        new_pal[idx + 2] = nb
    q.putpalette(new_pal)
    return q.convert("RGB")


def apply_ukiyoe_local(
    img: Image.Image,
    intensity: str = "medium",
    show_seal: bool = True,
) -> Image.Image:
    """
    浮世绘版画（Ukiyo-e Woodblock）本地风格引擎：
    - 边缘保真大色块归纳 + HSV 引导北斋/广重矿物颜料重映射 + 墨版粗细勾边 + 装裱细框 + 可选朱红方印
    """
    src = img.convert("RGB")
    w, h = src.size

    if intensity == "light":
        n_colors, edge_th, thicken, down_scale = 14, 72, False, 0.75
    elif intensity == "strong":
        n_colors, edge_th, thicken, down_scale = 8, 46, True, 0.50
    else:
        n_colors, edge_th, thicken, down_scale = 10, 56, False, 0.60

    # 1) 轻度降采样 + 中值滤波做木版色块归纳，速度极快且边缘不糊
    sw = max(64, int(round(w * down_scale)))
    sh = max(64, int(round(h * down_scale)))
    small = src.resize((sw, sh), Image.Resampling.BILINEAR)
    small = ImageOps.autocontrast(small, cutoff=1)
    small = small.filter(ImageFilter.MedianFilter(size=5))
    small = ImageEnhance.Color(small).enhance(1.25)
    small = ImageEnhance.Contrast(small).enhance(1.12)
    work = small.resize((w, h), Image.Resampling.BILINEAR)

    # 2) MedianCut 色块分割 + 浮世绘矿物颜料美学重映射
    woodblock = _remap_quantized_palette(
        work,
        num_colors=n_colors,
        mapper=lambda r, g, b: _map_color_ukiyoe(r, g, b, intensity=intensity),
    )

    # 3) 从原图提取干净结构墨线（主版 Keyblock）
    edge_mask = _extract_ink_edges(src.convert("L"), threshold=edge_th, thicken=thicken)
    sumi_ink = Image.new("RGB", (w, h), (20, 22, 26))
    woodblock.paste(sumi_ink, mask=edge_mask)

    # 4) 浮世绘木版和纸装裱细框（4px 和纸白边 + 1px 墨线）
    draw = ImageDraw.Draw(woodblock)
    draw.rectangle([0, 0, w - 1, h - 1], outline=(248, 244, 232), width=4)
    draw.rectangle([4, 4, w - 5, h - 5], outline=(22, 24, 30), width=1)

    if show_seal:
        _draw_ukiyoe_red_seal(woodblock)

    return woodblock


def _map_color_pop_comic(r: int, g: int, b: int, intensity: str = "medium") -> Tuple[int, int, int]:
    """复古波普漫画高对比色板映射（中性高亮保持白/淡黄，暗部用蓝/黑，高饱和区域明快鲜艳）。"""
    h, s, v = _rgb_to_hsv_deg(r, g, b)
    sat_gate = 0.24 if intensity == "strong" else 0.30

    if v < 0.24:
        return (18, 18, 22)
    if s < sat_gate:
        if v >= 0.72:
            return (252, 252, 250)  # 漫画纸白
        if v >= 0.48:
            return (248, 228, 128) if r >= b + 8 else (164, 198, 238)
        return (36, 92, 206)        # 漫画蓝影

    if h < 18.0 or h >= 332.0:
        return (230, 38, 38)        # 波普红
    if h < 66.0:
        return (248, 214, 24)       # 波普黄
    if h < 165.0:
        return (42, 166, 76)        # 波普绿
    if h < 260.0:
        return (28, 96, 222)        # 波普蓝
    return (214, 62, 118)           # 波普洋红（E6 抖动为红+蓝）


def apply_pop_comic_local(img: Image.Image, intensity: str = "medium") -> Image.Image:
    """
    复古波普漫画（Pop Comic）本地风格引擎：
    - MedianCut 分区 + 波普高饱和重映射 + 漫画暗部 Ben-Day 网点 + 粗黑漫画描边
    """
    src = img.convert("RGB")
    w, h = src.size

    if intensity == "light":
        n_colors, edge_th, thicken, shadow_cutoff = 12, 66, False, 68
    elif intensity == "strong":
        n_colors, edge_th, thicken, shadow_cutoff = 7, 44, True, 110
    else:
        n_colors, edge_th, thicken, shadow_cutoff = 9, 54, True, 88

    sw, sh = max(64, int(w * 0.65)), max(64, int(h * 0.65))
    small = src.resize((sw, sh), Image.Resampling.BILINEAR)
    small = ImageOps.autocontrast(small, cutoff=2)
    small = small.filter(ImageFilter.MedianFilter(size=3))
    small = ImageEnhance.Color(small).enhance(1.38)
    small = ImageEnhance.Contrast(small).enhance(1.18)
    work = small.resize((w, h), Image.Resampling.BILINEAR)

    comic = _remap_quantized_palette(
        work,
        num_colors=n_colors,
        mapper=lambda r, g, b: _map_color_pop_comic(r, g, b, intensity=intensity),
    )

    # 在中暗部叠加漫画 Ben-Day 黑色网点
    gray = src.convert("L")
    shadow_density = gray.point(
        lambda p: 0 if p > shadow_cutoff else int((shadow_cutoff - p) * 235 / max(1, shadow_cutoff))
    )
    screen = _build_halftone_screen(w, h, cell=4, phase_x=1, phase_y=1)
    dot_mask = _threshold_with_screen(shadow_density, screen, gamma=1.15)

    black_layer = Image.new("RGB", (w, h), (18, 18, 22))
    comic.paste(black_layer, mask=dot_mask)

    # 粗黑漫画轮廓线
    edge_mask = _extract_ink_edges(gray, threshold=edge_th, thicken=thicken)
    comic.paste(black_layer, mask=edge_mask)
    return comic


def apply_local_art_style(
    img: Image.Image,
    style: str,
    intensity: str = "medium",
    ukiyoe_seal: bool = True,
) -> Image.Image:
    st = str(style or "none").strip().lower()
    if st == "risograph":
        return apply_risograph_local(img, intensity=intensity)
    if st == "ukiyoe":
        return apply_ukiyoe_local(img, intensity=intensity, show_seal=ukiyoe_seal)
    if st == "pop_comic":
        return apply_pop_comic_local(img, intensity=intensity)
    return img.convert("RGB")


# ========== 可选 AI 深度重绘引擎（Gemini 原生图生图 + 永久缓存 + 每日限额 + 自动降级） ==========

AI_STYLE_PROMPTS: Dict[str, str] = {
    "risograph": (
        "Transform this photograph into an authentic Japanese/European Risograph indie zine print "
        "designed specifically for a 6-color E-Ink Spectra 6 display (pure black, crisp white paper, "
        "vivid vermilion red, cobalt blue, sunflower yellow, emerald green). "
        "Use bold flat spot-color ink layers, subtle halftone grain, slight vintage 2px plate misregistration, "
        "generous paper white breathing room, strong contrast, NO murky gradients, NO text, NO borders or watermarks. "
        "Faithfully preserve the main subjects and composition of the original photo."
    ),
    "ukiyoe": (
        "Transform this photograph into a masterpiece Japanese Ukiyo-e woodblock print (in the tradition of "
        "Hokusai and Hiroshige) tailored for a 6-color E-Ink Spectra 6 display. "
        "Use crisp sumi-ink woodblock outlines, clean flat mineral-pigment color blocks in Prussian blue, "
        "vermilion red, warm ochre yellow, pine green, black ink, and warm washi paper white. "
        "Bold simplified shapes, high contrast, NO photorealistic gradients, NO text or watermarks. "
        "Faithfully preserve the main subjects and composition of the original photo."
    ),
    "pop_comic": (
        "Transform this photograph into a vibrant retro graphic-novel / pop-art comic illustration "
        "tailored for a 6-color E-Ink Spectra 6 display (pure black, white, vivid red, yellow, blue, green). "
        "Use crisp bold black ink outlines, clean flat cel-shaded color blocks, subtle comic halftone dots in shadows, "
        "high contrast, NO text, NO speech bubbles, NO watermarks. "
        "Faithfully preserve the main subjects and composition of the original photo."
    ),
}


def _extract_gemini_api_key(api_channels: Optional[Sequence[Dict[str, Any]]] = None, explicit_key: str = "") -> str:
    if explicit_key and explicit_key not in ("YOUR_GEMINI_API_KEY",):
        return explicit_key.strip()
    for ch in (api_channels or ()):
        url = str(ch.get("api_url") or "")
        key = str(ch.get("api_key") or "").strip()
        if key and key != "YOUR_GEMINI_API_KEY" and "generativelanguage.googleapis.com" in url:
            return key
    return ""


def _read_daily_usage(usage_file: Path, today_iso: str) -> int:
    if not usage_file.is_file():
        return 0
    try:
        doc = json.loads(usage_file.read_text(encoding="utf-8"))
        if isinstance(doc, dict) and doc.get("date") == today_iso:
            return int(doc.get("count") or 0)
    except Exception:
        pass
    return 0


def _increment_daily_usage(usage_file: Path, today_iso: str) -> int:
    count = _read_daily_usage(usage_file, today_iso) + 1
    usage_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = usage_file.with_suffix(".tmp")
    tmp.write_text(json.dumps({"date": today_iso, "count": count}, indent=2), encoding="utf-8")
    os.replace(tmp, usage_file)
    return count


def _call_gemini_image_restyle(
    img: Image.Image,
    style: str,
    api_key: str,
    model_name: str = "gemini-2.5-flash-image",
    timeout: float = 45.0,
) -> Tuple[Optional[Image.Image], str]:
    """
    调用 Google Gemini 原生 generateContent 图生图接口。
    返回 (PIL.Image or None, error_message)。
    """
    if not api_key:
        return None, "未检测到可用的 Gemini API Key"

    prompt = AI_STYLE_PROMPTS.get(style)
    if not prompt:
        return None, f"不支持的 AI 风格: {style}"

    # 压缩参考图到 1024px 以内加快上传
    ref = img.convert("RGB")
    ref.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    ref.save(buf, format="JPEG", quality=90)
    b64_img = base64.b64encode(buf.getvalue()).decode("ascii")

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
    payload = {
        "contents": [
            {
                "parts": [
                    {"text": prompt},
                    {"inline_data": {"mime_type": "image/jpeg", "data": b64_img}},
                ]
            }
        ],
        "generationConfig": {
            "responseModalities": ["IMAGE", "TEXT"],
        },
    }

    try:
        resp = requests.post(
            url,
            params={"key": api_key},
            headers={"Content-Type": "application/json"},
            json=payload,
            timeout=timeout,
        )
    except Exception as exc:
        return None, f"无法连接 Gemini 图生图接口（可能代理未通）：{exc}"

    if resp.status_code != 200:
        detail = ""
        try:
            err_json = resp.json()
            detail = str((err_json.get("error") or {}).get("message") or "")[:140]
        except Exception:
            detail = (resp.text or "")[:140]
        if resp.status_code in (402, 403):
            return None, f"Gemini 图生图需要开通计费账户（HTTP {resp.status_code}）"
        if resp.status_code == 404:
            return None, f"模型 {model_name} 不可用或已下线（HTTP 404）"
        if resp.status_code == 429:
            return None, "Gemini 图生图触发频率/配额限制（HTTP 429）"
        return None, f"Gemini 图生图失败（HTTP {resp.status_code}）：{detail}"

    try:
        data = resp.json()
        for cand in (data.get("candidates") or []):
            parts = (cand.get("content") or {}).get("parts") or []
            for part in parts:
                inline = part.get("inlineData") or part.get("inline_data")
                if isinstance(inline, dict) and inline.get("data"):
                    raw_bytes = base64.b64decode(inline["data"])
                    out_img = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
                    return out_img, ""
        return None, "Gemini 返回内容中未包含图像数据"
    except Exception as exc:
        return None, f"解析 Gemini 返回图像失败：{exc}"


def stylize_photo_for_e6(
    img: Image.Image,
    settings: Optional[Dict[str, Any]],
    photo_id: str = "",
    orientation: str = "landscape",
    cache_dir: Optional[Path] = None,
    api_channels: Optional[Sequence[Dict[str, Any]]] = None,
    explicit_api_key: str = "",
    allow_ai_call: bool = True,
) -> Tuple[Image.Image, Dict[str, Any]]:
    """
    统一艺术风格化入口：
    - art_style == 'none' 时直接返回原图
    - art_engine == 'local' 时运行纯本地 Spectra 6 专属艺术引擎（免费/离线/极速）
    - art_engine == 'ai' 时优先查本地永久缓存 -> 未命中且未超每日限额时调用 Gemini 图生图 -> 失败自动降级到本地引擎
    返回 (styled_rgb_image, metadata_dict)。
    """
    cfg = normalize_creative_settings(settings)
    style = cfg["art_style"]
    engine = cfg["art_engine"]
    intensity = cfg["art_intensity"]
    ukiyoe_seal = bool(cfg["art_ukiyoe_seal"])

    meta: Dict[str, Any] = {
        "style": style,
        "requested_engine": engine,
        "actual_engine": "none",
        "intensity": intensity,
        "cache_hit": False,
        "fallback_reason": "",
    }

    if style == "none":
        return img.convert("RGB"), meta

    # 1) 尝试 AI 深度重绘（带永久缓存 + 每日限额 + 自动降级）
    if engine == "ai":
        ai_model = cfg["art_ai_model"]
        daily_limit = int(cfg["art_ai_daily_limit"])
        key_seed = f"{photo_id}:{style}:{ai_model}:{orientation}"
        cache_key = hashlib.sha256(key_seed.encode("utf-8")).hexdigest()[:20]
        cache_file = (cache_dir / f"ai_{style}_{cache_key}.png") if (cache_dir and photo_id) else None

        if cache_file and cache_file.is_file():
            try:
                cached_img = Image.open(cache_file).convert("RGB")
                if cached_img.size != img.size:
                    cached_img = ImageOps.fit(cached_img, img.size, method=Image.Resampling.LANCZOS)
                meta["actual_engine"] = "ai"
                meta["cache_hit"] = True
                return cached_img, meta
            except Exception:
                pass

        if not allow_ai_call:
            meta["fallback_reason"] = "实时预览模式默认使用本地风格引擎以节省 AI 额度"
        else:
            today_iso = dt.date.today().isoformat()
            usage_file = (cache_dir / "ai_daily_usage.json") if cache_dir else None
            used_today = _read_daily_usage(usage_file, today_iso) if usage_file else 0
            if usage_file and used_today >= daily_limit:
                meta["fallback_reason"] = f"今日 AI 重绘已达上限（{used_today}/{daily_limit} 张），已自动切换本地风格引擎"
            else:
                api_key = _extract_gemini_api_key(api_channels=api_channels, explicit_key=explicit_api_key)
                ai_img, err = _call_gemini_image_restyle(
                    img,
                    style=style,
                    api_key=api_key,
                    model_name=ai_model,
                )
                if ai_img is not None:
                    if ai_img.size != img.size:
                        ai_img = ImageOps.fit(ai_img, img.size, method=Image.Resampling.LANCZOS)
                    if style == "ukiyoe" and ukiyoe_seal:
                        _draw_ukiyoe_red_seal(ai_img)
                    if cache_file:
                        try:
                            cache_file.parent.mkdir(parents=True, exist_ok=True)
                            tmp = cache_file.with_suffix(".tmp.png")
                            ai_img.save(tmp, format="PNG")
                            os.replace(tmp, cache_file)
                        except Exception:
                            pass
                    if usage_file:
                        try:
                            _increment_daily_usage(usage_file, today_iso)
                        except Exception:
                            pass
                    meta["actual_engine"] = "ai"
                    return ai_img, meta
                else:
                    meta["fallback_reason"] = f"{err}，已自动降级为本地风格引擎"

    # 2) 本地 Spectra 6 专属艺术引擎（直接运行或 AI 降级兜底）
    styled = apply_local_art_style(
        img,
        style=style,
        intensity=intensity,
        ukiyoe_seal=ukiyoe_seal,
    )
    meta["actual_engine"] = "local"
    return styled, meta


def get_art_cache_stats(cache_dir: Path) -> Dict[str, Any]:
    """统计本地 AI 艺术重绘缓存数量、占用体积与今日已用次数。"""
    today_iso = dt.date.today().isoformat()
    if not cache_dir.is_dir():
        return {"cached_images": 0, "total_bytes": 0, "ai_used_today": 0}
    files = list(cache_dir.glob("ai_*.png"))
    total_bytes = sum(f.stat().st_size for f in files if f.is_file())
    used_today = _read_daily_usage(cache_dir / "ai_daily_usage.json", today_iso)
    return {
        "cached_images": len(files),
        "total_bytes": total_bytes,
        "ai_used_today": used_today,
    }
