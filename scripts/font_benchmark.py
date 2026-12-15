#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Spectra 6 (7.3" E6, 800x480) 中文字体渲染 Benchmark 工具：
生成可复现的像素级对比图与实机可刷 192,000B .bin 样本，包括：
1. 800x480 原生分辨率测试图（严格 E6 六色调色板，零文字抖动）
2. 4 倍最近邻放大（NEAREST）像素检视图
3. 不同渲染模式对比（legacy / pillow_mono / freetype_mono / supersample 2x/4x/8x / bitmap）
4. 不同字号对比（16, 18, 20, 22, 24, 26, 28, 32px；点阵字体自动过滤仅测原生及整数倍字号）
5. 不同二值化阈值对比（110, 128, 145, 165, 185）
6. 不同字体/字重对比（自动探测已安装的 LXGW WenKai / Noto Sans SC / 文泉驿点阵 / ChillBitmap 等）
7. 实际横屏正文 + 日期地点 A/B 对比图（含 800x480 整图 PNG、192,000B .bin 及底部文字栏 4x 拼图）
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import render_daily_photo_73e as r73
from text_renderer import (
    FontRegistry,
    FontSpec,
    HAS_FREETYPE,
    TextRenderer,
    TextStyle,
    TypographyConfig,
    composite_text_mask,
)

BENCHMARK_SIZES: Tuple[int, ...] = (16, 18, 20, 22, 24, 26, 28, 32)
BENCHMARK_THRESHOLDS: Tuple[int, ...] = (110, 128, 145, 165, 185)

SAMPLE_CORPUS = {
    "complex": "繁鬱曦暖藏囊露骤檐影",
    "simple": "一二十日月山水风花雪",
    "alnum": "2025.03.22 08:00 E6 800x480",
    "punct": "，。！？、：「」《》——……·",
    "real_short": "它们在枝头聚众闹事，落单的却是一场无声雪。",
    "real_long": "有些地方不需要路径，因为脚踝已经沉浸在紫色里，风吹过树梢留下斑驳光影。",
    "mixed_line": "繁鬱曦暖 一二山水 2025.03.22 E6，。！？「雪」",
}


def _new_e6_canvas(width: int = 800, height: int = 480, bg_index: int = 1, palette_mode: str = "calibrated") -> Image.Image:
    pal_img = r73._build_palette_image(palette_mode)
    canvas = Image.new("P", (width, height), color=bg_index)
    canvas.putpalette(pal_img.getpalette())
    return canvas


def _save_native_and_4x(
    canvas_p: Image.Image,
    out_dir: Path,
    stem: str,
    *,
    palette_mode: str = "calibrated",
    save_bin: bool = False,
    zoom_crop: Optional[Tuple[int, int, int, int]] = None,
) -> Dict[str, Any]:
    rgb = r73.indexed_to_preview_rgb(canvas_p, palette_mode=palette_mode)
    native_path = out_dir / f"{stem}_800x480.png"
    rgb.save(native_path, format="PNG")

    zoom_src = rgb.crop(zoom_crop) if zoom_crop is not None else rgb
    zoom_img = zoom_src.resize(
        (zoom_src.width * 4, zoom_src.height * 4),
        Image.Resampling.NEAREST,
    )
    zoom_path = out_dir / f"{stem}_4x.png"
    zoom_img.save(zoom_path, format="PNG")

    unique_idx = sorted(set(canvas_p.tobytes()))
    rec: Dict[str, Any] = {
        "native_png": native_path.name,
        "zoom_4x_png": zoom_path.name,
        "size": list(canvas_p.size),
        "palette_indices_used": unique_idx,
        "strict_e6_valid": set(unique_idx).issubset({0, 1, 2, 3, 4, 5}),
    }
    if save_bin and canvas_p.size == (r73.EPD_WIDTH, r73.EPD_HEIGHT):
        raw = r73.pack_e6_4bpp(canvas_p)
        bin_path = out_dir / f"{stem}_800x480.bin"
        bin_path.write_bytes(raw)
        rec["bin_file"] = bin_path.name
        rec["bin_bytes"] = len(raw)
    return rec


def _count_mask_ink(mask: Image.Image) -> int:
    return sum(bin(b).count("1") for b in mask.tobytes())


def _create_synthetic_photo(path: Path) -> Path:
    """生成用于 A/B 实景排版测试的模拟自然风景照（无外部图片依赖）。"""
    img = Image.new("RGB", (1200, 900), (48, 128, 210))
    draw = ImageDraw.Draw(img)
    # 柔和天空渐变
    for y in range(480):
        r = int(42 + 95 * (y / 480))
        g = int(115 + 85 * (y / 480))
        b = int(205 + 30 * (y / 480))
        draw.line([(0, y), (1200, y)], fill=(r, g, b))
    # 太阳
    draw.ellipse((860, 70, 1060, 270), fill=(252, 222, 72))
    # 远山与林地
    draw.polygon([(0, 560), (260, 320), (580, 520), (880, 300), (1200, 500), (1200, 900), (0, 900)], fill=(38, 118, 58))
    # 红色小屋
    draw.rectangle((180, 480, 460, 740), fill=(196, 46, 42))
    draw.polygon([(150, 480), (320, 360), (490, 480)], fill=(140, 32, 32))
    draw.rectangle((285, 580, 355, 740), fill=(240, 226, 178))
    img.save(path, format="JPEG", quality=92)
    return path


def _select_benchmark_fonts(registry: FontRegistry, explicit_fonts: Sequence[str]) -> List[FontSpec]:
    selected: List[FontSpec] = []
    seen = set()

    def _add(sp: Optional[FontSpec]) -> None:
        if sp is None:
            return
        uid = (sp.path, sp.face_index)
        if uid not in seen:
            selected.append(sp)
            seen.add(uid)

    if explicit_fonts:
        for ref in explicit_fonts:
            _add(registry.resolve(ref))
    else:
        preferred = (
            "lxgw_wenkai_screen",
            "lxgw_wenkai_regular",
            "lxgw_wenkai_medium",
            "noto_sans_sc_regular",
            "noto_sans_sc_medium",
            "noto_sans_sc_bold",
            "wqy_zenhei_sharp",
            "chillbitmap_16px",
            "unifont_16px",
            "wqy_zenhei_regular",
        )
        for k in preferred:
            _add(registry.get(k))
        if not selected:
            for sp in registry.list_fonts()[:4]:
                _add(sp)

    return selected


def _draw_label(canvas_p: Image.Image, tr: TextRenderer, x: int, y: int, label: str, fg_index: int = 4) -> None:
    st = TextStyle(font="noto_sans_sc_regular", size=14, mode="freetype_mono", color_index=fg_index)
    mask = tr.render_text_mask(canvas_p.size, [(x, y, label, st)])
    composite_text_mask(canvas_p, mask, (0, 0), fg_index=fg_index, fill_bg=False)


def _draw_hrule(canvas_p: Image.Image, y: int, color_index: int = 0) -> None:
    if 0 <= y < canvas_p.height:
        canvas_p.paste(color_index, (0, y, canvas_p.width, y + 1))


def run_modes_sheet(
    tr: TextRenderer,
    primary_font: FontSpec,
    bitmap_font: Optional[FontSpec],
    out_dir: Path,
    palette_mode: str,
) -> Dict[str, Any]:
    """1. 不同渲染模式对比图（800x480 + 4x 放大）。"""
    canvas = _new_e6_canvas(800, 480, bg_index=1, palette_mode=palette_mode)
    _draw_label(
        canvas,
        tr,
        16,
        8,
        f"E6 Modes Comparison | Font: {primary_font.family} ({primary_font.weight}) | 22px (Bitmap: 16px)",
        fg_index=4,
    )
    _draw_hrule(canvas, 28, color_index=0)

    mode_cases: List[Tuple[str, TextStyle]] = [
        ("legacy (thr=165)", TextStyle(font=primary_font.key, size=22, mode="legacy", threshold=165)),
        ("pillow_mono", TextStyle(font=primary_font.key, size=22, mode="pillow_mono")),
        ("freetype_mono", TextStyle(font=primary_font.key, size=22, mode="freetype_mono")),
        ("supersample 2x (128)", TextStyle(font=primary_font.key, size=22, mode="supersample", supersample_scale=2, threshold=128)),
        ("supersample 4x (128)", TextStyle(font=primary_font.key, size=22, mode="supersample", supersample_scale=4, threshold=128)),
        ("supersample 8x (128)", TextStyle(font=primary_font.key, size=22, mode="supersample", supersample_scale=8, threshold=128)),
    ]
    if bitmap_font is not None:
        mode_cases.append(
            (
                f"bitmap 16px ({bitmap_font.key})",
                TextStyle(font=bitmap_font.key, size=16, mode="bitmap", strict_bitmap_size=True),
            )
        )

    rows_stats: List[Dict[str, Any]] = []
    y = 34
    row_h = 62
    full_line = "繁鬱曦暖 一二山水 2025.03.22，。！？落单的却是一场无声雪。"
    for label, style in mode_cases:
        _draw_label(canvas, tr, 14, y + 3, label, fg_index=3)
        t0 = time.perf_counter()
        mask = tr.render_text_mask(
            canvas.size,
            [(14, y + 23, full_line, style)],
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        composite_text_mask(canvas, mask, (0, 0), fg_index=0, fill_bg=False)
        rows_stats.append(
            {
                "label": label,
                "mode": style.mode,
                "size": style.size,
                "ink_pixels": _count_mask_ink(mask),
                "elapsed_ms": elapsed_ms,
            }
        )
        y += row_h
        _draw_hrule(canvas, y - 1, color_index=0)

    info = _save_native_and_4x(canvas, out_dir, "01_modes", palette_mode=palette_mode, save_bin=True)
    info["rows"] = rows_stats
    return info


def dataclasses_replace_size(style: TextStyle, new_size: int) -> TextStyle:
    return TextStyle(
        font=style.font,
        face_index=style.face_index,
        size=new_size,
        weight=style.weight,
        line_height=new_size + 4,
        letter_spacing=style.letter_spacing,
        mode=style.mode,
        threshold=style.threshold,
        supersample_scale=style.supersample_scale,
        color_index=style.color_index,
        bg_color_index=style.bg_color_index,
        fallback_fonts=style.fallback_fonts,
        strict_bitmap_size=style.strict_bitmap_size,
    )


def run_sizes_sheet(
    tr: TextRenderer,
    font_spec: FontSpec,
    mode: str,
    out_dir: Path,
    palette_mode: str,
) -> Dict[str, Any]:
    """2. 不同字号对比图（16..32px；点阵字体自动跳过非整数倍字号）。"""
    canvas = _new_e6_canvas(800, 480, bg_index=1, palette_mode=palette_mode)
    _draw_label(
        canvas,
        tr,
        16,
        8,
        f"Size Sweep | {font_spec.family} ({font_spec.weight}) | mode={mode}",
        fg_index=4,
    )
    _draw_hrule(canvas, 28, color_index=0)

    tested: List[int] = []
    skipped: List[int] = []
    y = 36
    sample = f"{SAMPLE_CORPUS['complex']} {SAMPLE_CORPUS['simple']} {SAMPLE_CORPUS['alnum']} {SAMPLE_CORPUS['punct']}"

    for sz in BENCHMARK_SIZES:
        st = TextStyle(
            font=font_spec.key,
            size=sz,
            mode=mode,
            threshold=128 if mode == "supersample" else 165,
            strict_bitmap_size=(mode == "bitmap"),
        )
        if mode == "bitmap" and not tr.is_size_supported_for_bitmap(st):
            skipped.append(sz)
            continue

        if y + sz + 14 > 474:
            break
        _draw_label(canvas, tr, 14, y + max(0, (sz - 14) // 2), f"{sz:2d}px", fg_index=3)
        mask = tr.render_text_mask(canvas.size, [(62, y, sample, st)])
        composite_text_mask(canvas, mask, (0, 0), fg_index=0, fill_bg=False)
        tested.append(sz)
        y += sz + 16
        _draw_hrule(canvas, y - 4, color_index=0)

    stem = f"02_sizes_{font_spec.key}_{mode}"
    info = _save_native_and_4x(canvas, out_dir, stem, palette_mode=palette_mode, save_bin=False)
    info.update({"font": font_spec.key, "mode": mode, "tested_sizes": tested, "skipped_sizes": skipped})
    return info


def run_thresholds_sheet(
    tr: TextRenderer,
    font_spec: FontSpec,
    out_dir: Path,
    palette_mode: str,
) -> Dict[str, Any]:
    """3. 不同二值化阈值对比图（110, 128, 145, 165, 185；同时对比 legacy 与 supersample 4x）。"""
    canvas = _new_e6_canvas(800, 480, bg_index=1, palette_mode=palette_mode)
    _draw_label(
        canvas,
        tr,
        16,
        8,
        f"Threshold Sweep (110/128/145/165/185) | {font_spec.family} 22px | Left: legacy / Right: supersample 4x",
        fg_index=4,
    )
    _draw_hrule(canvas, 28, color_index=0)
    canvas.paste(0, (400, 28, 401, 480))

    stats: List[Dict[str, Any]] = []
    y = 38
    step_y = 86
    left_sample = "繁鬱曦暖 2025.03.22"
    left_line2 = "落单的却是一场无声雪。"

    for thr in BENCHMARK_THRESHOLDS:
        _draw_label(canvas, tr, 14, y, f"legacy thr={thr}", fg_index=3)
        _draw_label(canvas, tr, 414, y, f"supersample 4x thr={thr}", fg_index=3)

        st_leg = TextStyle(font=font_spec.key, size=22, mode="legacy", threshold=thr)
        st_ss = TextStyle(font=font_spec.key, size=22, mode="supersample", supersample_scale=4, threshold=thr)

        m_leg = tr.render_text_mask(canvas.size, [(14, y + 18, left_sample, st_leg), (14, y + 48, left_line2, st_leg)])
        m_ss = tr.render_text_mask(canvas.size, [(414, y + 18, left_sample, st_ss), (414, y + 48, left_line2, st_ss)])

        composite_text_mask(canvas, m_leg, (0, 0), fg_index=0, fill_bg=False)
        composite_text_mask(canvas, m_ss, (0, 0), fg_index=0, fill_bg=False)

        stats.append(
            {
                "threshold": thr,
                "legacy_ink_px": _count_mask_ink(m_leg),
                "supersample_4x_ink_px": _count_mask_ink(m_ss),
            }
        )
        y += step_y
        _draw_hrule(canvas, y - 4, color_index=0)

    info = _save_native_and_4x(canvas, out_dir, "03_thresholds", palette_mode=palette_mode, save_bin=True)
    info["rows"] = stats
    return info


def run_fonts_weights_sheet(
    tr: TextRenderer,
    fonts: Sequence[FontSpec],
    out_dir: Path,
    palette_mode: str,
) -> Dict[str, Any]:
    """4. 不同字体与字重对比图（同屏对比 Regular / Medium / Bold / Bitmap）。"""
    canvas = _new_e6_canvas(800, 480, bg_index=1, palette_mode=palette_mode)
    _draw_label(
        canvas,
        tr,
        16,
        8,
        "Fonts & Weights Comparison (Vector: freetype_mono 22px | Bitmap: native 16px)",
        fg_index=4,
    )
    _draw_hrule(canvas, 28, color_index=0)

    rows_meta: List[Dict[str, Any]] = []
    y = 34
    row_h = 62
    full_line = "繁鬱曦暖 一二山水 2025.03.22，。！？落单的却是一场无声雪。"
    for sp in fonts[:7]:
        mode = "bitmap" if sp.is_bitmap else "freetype_mono"
        sz = 16 if sp.is_bitmap else 22
        st = TextStyle(font=sp.key, size=sz, mode=mode, strict_bitmap_size=sp.is_bitmap)
        if sp.is_bitmap and not tr.is_size_supported_for_bitmap(st):
            continue
        _draw_label(canvas, tr, 14, y + 3, f"{sp.family} [{sp.weight}] ({sp.font_format}, {mode} {sz}px)", fg_index=3)
        mask = tr.render_text_mask(
            canvas.size,
            [(14, y + 23, full_line, st)],
        )
        composite_text_mask(canvas, mask, (0, 0), fg_index=0, fill_bg=False)
        rows_meta.append({"font": sp.to_dict(), "mode": mode, "size": sz, "ink_pixels": _count_mask_ink(mask)})
        y += row_h
        _draw_hrule(canvas, y - 1, color_index=0)

    info = _save_native_and_4x(canvas, out_dir, "04_fonts_weights", palette_mode=palette_mode, save_bin=True)
    info["rows"] = rows_meta
    return info


def run_real_layout_ab(
    tr: TextRenderer,
    primary_font: FontSpec,
    bitmap_font: Optional[FontSpec],
    photo_path: Path,
    out_dir: Path,
    palette_mode: str,
) -> Dict[str, Any]:
    """5. 实际横屏正文 + 日期/地点 A/B 对比图（输出 800x480 整图 PNG、实机 .bin 及 4x 底部文字拼图）。"""
    item = {
        "path": str(photo_path),
        "date": "2025-03-22",
        "md": "03-22",
        "side": SAMPLE_CORPUS["real_short"],
        "memory": 86.5,
        "lat": 31.2304,
        "lon": 121.4737,
        "city": "上海",
    }

    variants: List[Tuple[str, TypographyConfig]] = [
        (
            "A_legacy_165",
            TypographyConfig.from_dict(None, default_font=primary_font.path, default_mode="legacy", default_threshold=165),
        ),
        (
            "B_pillow_mono",
            TypographyConfig.from_dict(None, default_font=primary_font.path, default_mode="pillow_mono"),
        ),
        (
            "C_freetype_mono",
            TypographyConfig.from_dict(None, default_font=primary_font.path, default_mode="freetype_mono"),
        ),
        (
            "D_supersample_4x_128",
            TypographyConfig.from_dict(
                None,
                default_font=primary_font.path,
                default_mode="supersample",
                default_threshold=128,
                default_supersample_scale=4,
            ),
        ),
    ]
    if bitmap_font is not None:
        variants.append(
            (
                "E_bitmap_meta_16px",
                TypographyConfig.from_dict(
                    {
                        "caption_single": {"font": primary_font.key, "size": 22, "mode": "freetype_mono"},
                        "caption_multi": {"font": primary_font.key, "size": 19, "mode": "freetype_mono"},
                        "meta_date": {"font": bitmap_font.key, "size": 16, "size_compact": 16, "mode": "bitmap"},
                        "meta_location": {"font": bitmap_font.key, "size": 16, "size_compact": 16, "mode": "bitmap"},
                    },
                    default_font=primary_font.path,
                    default_mode="freetype_mono",
                ),
            )
        )

    results: List[Dict[str, Any]] = []
    bar_crops_rgb: List[Tuple[str, Image.Image]] = []

    for tag, typo in variants:
        idx_img = r73.render_e6_indexed(
            item,
            orientation="landscape",
            palette_mode=palette_mode,
            font_path=primary_font.path,
            text_mode=typo.default_mode,
            text_threshold=typo.default_threshold,
            supersample_scale=typo.default_supersample_scale,
            typography=typo,
            text_renderer=tr,
        )
        # 校验底部文字栏绝对不含彩色抖动噪点（仅允许黑 0 / 白 1）
        bar_crop_p = idx_img.crop((0, 480 - typo.landscape_bar_height, 800, 480))
        bar_indices = sorted(set(bar_crop_p.tobytes()))
        info = _save_native_and_4x(
            idx_img,
            out_dir,
            f"05_ab_{tag}",
            palette_mode=palette_mode,
            save_bin=True,
            zoom_crop=(0, 480 - typo.landscape_bar_height, 800, 480),
        )
        info["variant"] = tag
        info["text_bar_indices"] = bar_indices
        info["text_bar_dither_free"] = set(bar_indices).issubset({0, 1})
        results.append(info)

        rgb = r73.indexed_to_preview_rgb(idx_img, palette_mode=palette_mode)
        bar_crops_rgb.append((tag, rgb.crop((0, 480 - typo.landscape_bar_height, 800, 480))))

    # 生成底部文字栏 4x 横向 A/B 叠拼对比总图（最直观像素验收）
    strip_h = 84
    header_h = 26
    total_h = len(bar_crops_rgb) * (strip_h + header_h)
    stacked = _new_e6_canvas(800, total_h, bg_index=1, palette_mode=palette_mode)
    stacked_rgb = r73.indexed_to_preview_rgb(stacked, palette_mode=palette_mode)
    y = 0
    for tag, crop in bar_crops_rgb:
        lbl_canvas = _new_e6_canvas(800, header_h, bg_index=1, palette_mode=palette_mode)
        _draw_label(lbl_canvas, tr, 12, 5, f"A/B Variant: {tag}", fg_index=4)
        stacked_rgb.paste(r73.indexed_to_preview_rgb(lbl_canvas, palette_mode=palette_mode), (0, y))
        stacked_rgb.paste(crop, (0, y + header_h))
        y += header_h + strip_h

    stacked_1x_path = out_dir / "05_ab_textbar_stack_1x.png"
    stacked_4x_path = out_dir / "05_ab_textbar_stack_4x.png"
    stacked_rgb.save(stacked_1x_path, format="PNG")
    stacked_rgb.resize((stacked_rgb.width * 4, stacked_rgb.height * 4), Image.Resampling.NEAREST).save(
        stacked_4x_path, format="PNG"
    )

    return {
        "variants": results,
        "stack_1x_png": stacked_1x_path.name,
        "stack_4x_png": stacked_4x_path.name,
    }


def run_benchmark(
    out_dir: Path,
    *,
    font_dirs: Optional[Sequence[Path]] = None,
    explicit_fonts: Sequence[str] = (),
    photo_path: Optional[Path] = None,
    palette_mode: str = "calibrated",
) -> Dict[str, Any]:
    out_dir = Path(out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    registry = FontRegistry(search_dirs=font_dirs)
    tr = TextRenderer(registry=registry)
    fonts = _select_benchmark_fonts(registry, explicit_fonts)
    if not fonts:
        raise RuntimeError("未在系统中找到可用中文字体，请通过 --font-dir 或 --font 指定字体路径")

    primary_vector = next((f for f in fonts if not f.is_bitmap), fonts[0])
    primary_bitmap = next((f for f in fonts if f.is_bitmap), None)

    summary: Dict[str, Any] = {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "has_freetype": HAS_FREETYPE,
        "palette_mode": palette_mode,
        "primary_vector_font": primary_vector.to_dict(),
        "primary_bitmap_font": primary_bitmap.to_dict() if primary_bitmap else None,
        "discovered_fonts": [f.to_dict() for f in fonts],
        "sheets": {},
    }

    summary["sheets"]["modes"] = run_modes_sheet(tr, primary_vector, primary_bitmap, out_dir, palette_mode)
    summary["sheets"]["sizes_vector_freetype_mono"] = run_sizes_sheet(
        tr, primary_vector, "freetype_mono", out_dir, palette_mode
    )
    summary["sheets"]["sizes_vector_supersample"] = run_sizes_sheet(
        tr, primary_vector, "supersample", out_dir, palette_mode
    )
    if primary_bitmap is not None:
        summary["sheets"]["sizes_bitmap"] = run_sizes_sheet(tr, primary_bitmap, "bitmap", out_dir, palette_mode)
    summary["sheets"]["thresholds"] = run_thresholds_sheet(tr, primary_vector, out_dir, palette_mode)
    summary["sheets"]["fonts_weights"] = run_fonts_weights_sheet(tr, fonts, out_dir, palette_mode)

    with tempfile.TemporaryDirectory() as td:
        actual_photo = Path(photo_path).expanduser().resolve() if photo_path else _create_synthetic_photo(Path(td) / "synthetic.jpg")
        summary["sheets"]["real_layout_ab"] = run_real_layout_ab(
            tr, primary_vector, primary_bitmap, actual_photo, out_dir, palette_mode
        )

    summary_path = out_dir / "summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Spectra 6 E6 中文字体渲染 Benchmark 生成器")
    parser.add_argument(
        "--out-dir",
        default=str(ROOT_DIR / "output" / "font_benchmark"),
        help="Benchmark 输出目录（默认 ./output/font_benchmark）",
    )
    parser.add_argument(
        "--font-dir",
        action="append",
        default=[],
        help="附加字体目录，可多次指定（如 /data/fonts）",
    )
    parser.add_argument(
        "--font",
        action="append",
        default=[],
        help="显式指定参与对比的字体名或路径，可多次指定",
    )
    parser.add_argument(
        "--photo",
        default=None,
        help="可选：指定一张真实照片用于横屏 A/B 实景布局对比",
    )
    parser.add_argument(
        "--palette",
        choices=("calibrated", "standard"),
        default="calibrated",
        help="预览图 E6 色板模式（默认 calibrated）",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    font_dirs = [Path(d) for d in args.font_dir] if args.font_dir else None
    summary = run_benchmark(
        Path(args.out_dir),
        font_dirs=font_dirs,
        explicit_fonts=args.font,
        photo_path=Path(args.photo) if args.photo else None,
        palette_mode=args.palette,
    )
    print(f"[FontBenchmark] 完成！输出目录: {Path(args.out_dir).resolve()}")
    print(f"[FontBenchmark] FreeType 可用: {summary['has_freetype']}")
    print(f"[FontBenchmark] 主矢量字体: {summary['primary_vector_font']['family']} ({summary['primary_vector_font']['weight']})")
    if summary["primary_bitmap_font"]:
        print(f"[FontBenchmark] 主点阵字体: {summary['primary_bitmap_font']['family']} {summary['primary_bitmap_font']['native_sizes']}")
    print(f"[FontBenchmark] 汇总报告: {Path(args.out_dir).resolve() / 'summary.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
