#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

import render_daily_photo_73e as r73
from scripts.font_benchmark import run_benchmark
from text_renderer import (
    FontRegistry,
    HAS_FREETYPE,
    TextRenderer,
    TextStyle,
    TypographyConfig,
    UnsupportedBitmapSizeError,
    VALID_SUPERSAMPLE_SCALES,
    VALID_TEXT_MODES,
    composite_text_mask,
)


def _make_test_photo(path: Path) -> None:
    img = Image.new("RGB", (1000, 750), (35, 130, 215))
    d = ImageDraw.Draw(img)
    d.ellipse((680, 60, 860, 240), fill=(248, 215, 50))
    d.rectangle((140, 340, 420, 620), fill=(195, 42, 38))
    d.rectangle((0, 560, 1000, 750), fill=(36, 140, 60))
    img.save(path, format="JPEG", quality=90)


class TestTextRendererV2(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.photo_path = self.root / "sample.jpg"
        _make_test_photo(self.photo_path)
        self.registry = FontRegistry()
        self.renderer = TextRenderer(registry=self.registry)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_all_five_modes_render_clean_1bit_masks(self) -> None:
        text = "繁鬱曦暖 一二山水 2025.03.22 E6，。！？「雪」"
        for mode in VALID_TEXT_MODES:
            size = 16 if mode == "bitmap" else 22
            style = TextStyle(mode=mode, size=size)
            mask = self.renderer.render_text_mask((520, 48), [(10, 8, text, style)], divider_y=0)
            self.assertEqual(mask.mode, "1")
            self.assertEqual(mask.size, (520, 48))
            bbox = mask.getbbox()
            self.assertIsNotNone(bbox, f"mode={mode} 未渲染出任何前景像素")
            # 确认宽度测量为正
            self.assertGreater(self.renderer.measure_text(text, style), 40.0)

    def test_supersample_scales_2x_4x_8x_all_work(self) -> None:
        text = "它们在枝头聚众闹事，落单的却是一场无声雪。"
        for scale in VALID_SUPERSAMPLE_SCALES:
            st = TextStyle(mode="supersample", size=22, supersample_scale=scale, threshold=128)
            mask = self.renderer.render_text_mask((600, 48), [(12, 8, text, st)])
            self.assertEqual(mask.mode, "1")
            self.assertIsNotNone(mask.getbbox())

    def test_bitmap_strict_integer_size_enforcement(self) -> None:
        bmp_spec = next((f for f in self.registry.list_fonts() if f.is_bitmap), None)
        if bmp_spec is None or not HAS_FREETYPE:
            self.skipTest("环境未安装点阵字体或 freetype-py")

        # 原生字号 16px 与 2x 整数倍 32px 必须允许
        st16 = TextStyle(font=bmp_spec.key, size=16, mode="bitmap", strict_bitmap_size=True)
        st32 = TextStyle(font=bmp_spec.key, size=32, mode="bitmap", strict_bitmap_size=True)
        self.assertTrue(self.renderer.is_size_supported_for_bitmap(st16))
        self.assertTrue(self.renderer.is_size_supported_for_bitmap(st32))
        m16 = self.renderer.render_text_mask((400, 40), [(8, 8, "测试2025", st16)])
        m32 = self.renderer.render_text_mask((400, 60), [(8, 8, "测试2025", st32)])
        self.assertIsNotNone(m16.getbbox())
        self.assertIsNotNone(m32.getbbox())

        # 非整数倍字号（如 19px）在严格模式下必须被拦截
        st_bad = TextStyle(font=bmp_spec.key, size=19, mode="bitmap", strict_bitmap_size=True)
        self.assertFalse(self.renderer.is_size_supported_for_bitmap(st_bad))
        with self.assertRaises(UnsupportedBitmapSizeError):
            self.renderer.render_text_mask((400, 40), [(8, 8, "测试", st_bad)])

        # 非严格模式下安全回退，不崩溃
        st_soft = TextStyle(font=bmp_spec.key, size=19, mode="bitmap", strict_bitmap_size=False)
        m_soft = self.renderer.render_text_mask((400, 40), [(8, 8, "测试", st_soft)])
        self.assertIsNotNone(m_soft.getbbox())

    def test_composite_text_mask_enforces_e6_palette_and_isolates_photo(self) -> None:
        pal_img = r73._build_palette_image("calibrated")
        canvas = Image.new("P", (800, 480), color=2)  # 全部预填黄色(2)模拟照片区
        canvas.putpalette(pal_img.getpalette())

        st = TextStyle(mode="freetype_mono", size=22, color_index=3)  # E6 红色(3)
        mask = self.renderer.render_text_mask((800, 84), [(24, 16, "E6 原生红字测试", st)], divider_y=0)
        composite_text_mask(canvas, mask, (0, 396), fg_index=3, bg_index=1, fill_bg=True)

        # 上半照片区像素必须丝毫未动（全为 2）
        photo_region = set(canvas.crop((0, 0, 800, 396)).tobytes())
        self.assertEqual(photo_region, {2})

        # 下半文字区仅包含背景白(1)与指定前景红(3)，无任何抖动杂色
        text_region = set(canvas.crop((0, 396, 800, 480)).tobytes())
        self.assertEqual(text_region, {1, 3})

        # 非法色板索引必须报错
        with self.assertRaises(ValueError):
            composite_text_mask(canvas, mask, (0, 396), fg_index=6, bg_index=1)

    def test_legacy_baseline_pixel_parity_and_v2_pipeline_all_modes(self) -> None:
        item = {
            "path": str(self.photo_path),
            "date": "2025-03-22",
            "md": "03-22",
            "side": "它们在枝头聚众闹事，落单的却是一场无声雪。",
            "memory": 85.0,
            "lat": 31.2304,
            "lon": 121.4737,
            "city": "上海",
        }
        valid_hw = set(r73.E6_HW_INDICES)

        # 1) 验证默认 legacy 路径与原始 _render_text_bar_l + lut 像素完全一致
        legacy_img = r73.render_e6_indexed(item, orientation="landscape", text_mode="legacy", text_threshold=165)
        ref_bar_l = r73._render_text_bar_l(item, 800, 84, "landscape", r73.resolve_font_path(None))
        ref_bar_idx = ref_bar_l.point([0 if v < 165 else 1 for v in range(256)], mode="P")
        self.assertEqual(
            legacy_img.crop((0, 396, 800, 480)).tobytes(),
            ref_bar_idx.tobytes(),
        )

        # 2) 验证所有 5 种模式输出均为原生 800x480 / 192,000B / 合法六色 / 文字区零彩噪
        for mode in VALID_TEXT_MODES:
            idx_img = r73.render_e6_indexed(
                item,
                orientation="landscape",
                text_mode=mode,
                text_threshold=128 if mode == "supersample" else 165,
                text_renderer=self.renderer,
            )
            self.assertEqual(idx_img.size, (800, 480))
            self.assertTrue(set(idx_img.tobytes()).issubset({0, 1, 2, 3, 4, 5}))
            bar_pixels = set(idx_img.crop((0, 396, 800, 480)).tobytes())
            self.assertTrue(bar_pixels.issubset({0, 1}), f"mode={mode} 文字区出现非黑白杂色: {bar_pixels}")

            packed = r73.pack_e6_4bpp(idx_img)
            self.assertEqual(len(packed), r73.EPD_4BPP_BYTES)
            nibbles = {(b >> 4) & 0x0F for b in packed} | {b & 0x0F for b in packed}
            self.assertTrue(nibbles.issubset(valid_hw))

    def test_typography_semantic_role_overrides(self) -> None:
        item = {
            "path": str(self.photo_path),
            "date": "2025-03-22",
            "md": "03-22",
            "side": "风吹过林间小路，留下一场无声雪。",
            "memory": 88.0,
            "lat": None,
            "lon": None,
            "city": "上海",
        }
        # 日期指定 E6 蓝色(4)，正文保持黑色(0)
        typo = TypographyConfig.from_dict(
            {
                "caption_single": {"size": 24, "mode": "freetype_mono", "color_index": 0, "letter_spacing": 1},
                "meta_date": {"size": 18, "mode": "freetype_mono", "color_index": 4},
                "meta_location": {"size": 18, "mode": "freetype_mono", "color_index": 0},
            },
            default_mode="freetype_mono",
        )
        idx_img = r73.render_e6_indexed(item, orientation="landscape", typography=typo, text_renderer=self.renderer)
        bar_pixels = set(idx_img.crop((0, 396, 800, 480)).tobytes())
        # 应仅包含背景白(1)、正文黑(0)、日期蓝(4)
        self.assertEqual(bar_pixels, {0, 1, 4})

    def test_cjk_wrap_avoids_orphan_leading_punctuation(self) -> None:
        st = TextStyle(mode="freetype_mono", size=22)
        text = "一二三四五六七八，九十"
        # 宽度刚好容纳 8 个字，第 9 个字符是逗号，V2 折行应避免逗号孤立落到第二行首
        w8 = int(self.renderer.measure_text("一二三四五六七八", st))
        lines = self.renderer.wrap_text(text, st, max_width=w8, max_lines=2)
        self.assertEqual(len(lines), 2)
        self.assertFalse(lines[1].startswith("，"), f"第二行不应以标点开头: {lines}")

    def test_font_benchmark_script_generates_reproducible_outputs(self) -> None:
        out_dir = self.root / "bench_out"
        summary = run_benchmark(out_dir, photo_path=self.photo_path, palette_mode="calibrated")
        self.assertTrue((out_dir / "summary.json").is_file())
        parsed = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(parsed["palette_mode"], "calibrated")

        # 关键对比图与实机 .bin 均已生成且通过严格 E6 校验
        modes_info = summary["sheets"]["modes"]
        self.assertTrue(modes_info["strict_e6_valid"])
        self.assertEqual(modes_info["bin_bytes"], r73.EPD_4BPP_BYTES)
        self.assertTrue((out_dir / modes_info["native_png"]).is_file())
        self.assertTrue((out_dir / modes_info["zoom_4x_png"]).is_file())

        ab_info = summary["sheets"]["real_layout_ab"]
        self.assertTrue((out_dir / ab_info["stack_4x_png"]).is_file())
        for v in ab_info["variants"]:
            self.assertTrue(v["strict_e6_valid"])
            self.assertTrue(v["text_bar_dither_free"])
            self.assertEqual(v["bin_bytes"], r73.EPD_4BPP_BYTES)


if __name__ == "__main__":
    unittest.main()
