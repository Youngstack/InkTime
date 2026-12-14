#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import datetime as dt
import json
import random
import sqlite3
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

import render_daily_photo_73e as r73


def _make_sample_photo(path: Path, size=(1200, 900)) -> None:
    """生成带红黄蓝绿渐变的测试照片，验证 E6 六色抖动与裁剪效果。"""
    img = Image.new("RGB", size, (30, 120, 220))
    draw = ImageDraw.Draw(img)
    w, h = size
    # 太阳（黄/红）
    draw.ellipse((int(w * 0.65), int(h * 0.1), int(w * 0.85), int(h * 0.36)), fill=(250, 210, 40))
    # 红色建筑
    draw.rectangle((int(w * 0.12), int(h * 0.4), int(w * 0.45), int(h * 0.82)), fill=(205, 45, 45))
    # 绿色草地
    draw.rectangle((0, int(h * 0.72), w, h), fill=(40, 155, 65))
    # 白色云朵
    draw.ellipse((int(w * 0.15), int(h * 0.1), int(w * 0.42), int(h * 0.28)), fill=(250, 250, 250))
    img.save(path, format="JPEG", quality=92)


def _create_test_db(db_path: Path, photos: list[tuple]) -> None:
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE photo_scores (
            path TEXT PRIMARY KEY,
            exif_json TEXT,
            side_caption TEXT,
            memory_score REAL,
            exif_gps_lat REAL,
            exif_gps_lon REAL,
            exif_city TEXT
        )
        """
    )
    conn.executemany(
        """
        INSERT INTO photo_scores (path, exif_json, side_caption, memory_score, exif_gps_lat, exif_gps_lon, exif_city)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        photos,
    )
    conn.commit()
    conn.close()


class TestRender73E(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.photo_path = self.root / "sample.jpg"
        _make_sample_photo(self.photo_path)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_landscape_and_portrait_quantize_and_pack(self) -> None:
        item = {
            "path": str(self.photo_path),
            "date": "2023-12-12",
            "md": "12-12",
            "side": "冬日晴空下的红砖小屋，微风刚好吹过草地。",
            "memory": 88.5,
            "lat": 25.0330,
            "lon": 121.5654,
            "city": "台北",
        }
        valid_hw = set(r73.E6_HW_INDICES)  # {0, 1, 2, 3, 5, 6}

        for orient, expected_size in (("landscape", (800, 480)), ("portrait", (480, 800))):
            idx_img = r73.render_e6_indexed(item, orientation=orient)
            self.assertEqual(idx_img.size, expected_size)
            self.assertEqual(idx_img.mode, "P")

            # 索引图必须严格只包含 0..5
            unique_idx = set(idx_img.tobytes())
            self.assertTrue(unique_idx.issubset({0, 1, 2, 3, 4, 5}))
            self.assertGreaterEqual(len(unique_idx), 4)  # 应包含多种 E6 色彩

            # 底部文字区仅含黑(0)与白(1)，绝不允许彩色抖动噪点
            text_h = 84 if orient == "landscape" else 100
            text_crop = idx_img.crop((0, expected_size[1] - text_h, expected_size[0], expected_size[1]))
            self.assertTrue(set(text_crop.tobytes()).issubset({0, 1}))

            # 打包后固定为 192,000 字节，且所有 nibble 均属于合法硬件索引
            packed = r73.pack_e6_4bpp(idx_img)
            self.assertEqual(len(packed), r73.EPD_4BPP_BYTES)
            nibbles = set()
            for b in packed:
                nibbles.add((b >> 4) & 0x0F)
                nibbles.add(b & 0x0F)
            self.assertTrue(nibbles.issubset(valid_hw), f"发现非法 E6 nibble: {nibbles - valid_hw}")

            # 反向解码验证
            decoded = r73.decode_4bpp_to_rgb(packed)
            self.assertEqual(decoded.size, (800, 480))

    def test_rotate_4bpp_180_is_exact_involution(self) -> None:
        item = {
            "path": str(self.photo_path),
            "date": "2024-06-01",
            "md": "06-01",
            "side": "旋转验证",
            "memory": 90.0,
            "lat": None,
            "lon": None,
            "city": "深圳",
        }
        idx_img = r73.render_e6_indexed(item, orientation="landscape")
        packed = r73.pack_e6_4bpp(idx_img)

        rot1 = r73.rotate_4bpp_180(packed)
        rot2 = r73.rotate_4bpp_180(rot1)
        self.assertEqual(rot2, packed)

        # 验证与 PIL rotate(180) 结果逐像素完全一致
        pil_rot_packed = r73.pack_e6_4bpp(idx_img.rotate(180))
        self.assertEqual(rot1, pil_rot_packed)

    def test_render_daily_batch_generates_dual_orientations_and_meta(self) -> None:
        db_path = self.root / "photos.db"
        out_dir = self.root / "output"
        _create_test_db(
            db_path,
            [
                (
                    str(self.photo_path),
                    json.dumps({"datetime": "2022:12:12 10:30:00"}),
                    "那年今日的一束阳光",
                    92.0,
                    22.543,
                    114.057,
                    "深圳",
                ),
            ],
        )

        meta = r73.render_daily_batch(
            today=dt.date(2026, 12, 12),
            orientations=("landscape", "portrait"),
            count=1,
            palette_mode="calibrated",
            db_path=db_path,
            output_root=out_dir,
            rng=random.Random(42),
        )
        self.assertEqual(meta["count"], 1)
        self.assertEqual(meta["orientations"], ["landscape", "portrait"])

        meta_file = out_dir / "73e" / "meta.json"
        self.assertTrue(meta_file.exists())
        for orient in ("landscape", "portrait"):
            self.assertTrue((out_dir / "73e" / orient / "photo_0.bin").exists())
            self.assertTrue((out_dir / "73e" / orient / "photo_0.png").exists())
            self.assertTrue((out_dir / "73e" / orient / "latest.bin").exists())
            self.assertTrue((out_dir / "73e" / orient / "preview.png").exists())
            self.assertEqual((out_dir / "73e" / orient / "photo_0.bin").stat().st_size, 192000)

        # 预置多余旧索引 photo_3.bin 后再次按 count=1 渲染，应自动清理残留
        stale_bin = out_dir / "73e" / "landscape" / "photo_3.bin"
        stale_bin.write_bytes(b"stale")
        r73.render_daily_batch(
            today=dt.date(2026, 12, 12),
            orientations=("landscape",),
            count=1,
            palette_mode="calibrated",
            db_path=db_path,
            output_root=out_dir,
            rng=random.Random(42),
        )
        self.assertFalse(stale_bin.exists())

    def test_diverse_fallback_avoids_single_album_lock(self) -> None:
        # 模拟用户只有 3 月、7 月、10 月相册，但在 12 月 13 日（超出 14 天窗口）
        items = [
            {"path": "/p/mar1.jpg", "date": "2025-03-22", "md": "03-22", "memory": 85.0},
            {"path": "/p/mar2.jpg", "date": "2025-03-22", "md": "03-22", "memory": 82.0},
            {"path": "/p/jul1.jpg", "date": "2025-07-20", "md": "07-20", "memory": 88.0},
            {"path": "/p/oct1.jpg", "date": "2024-10-26", "md": "10-26", "memory": 90.0},
            {"path": "/p/oct2.jpg", "date": "2024-10-26", "md": "10-26", "memory": 86.0},
        ]
        chosen, info = r73.choose_photos_for_today(
            items,
            today=dt.date(2026, 12, 13),
            count=3,
            memory_threshold=70.0,
            rng=random.Random(99),
            fallback_mode="diverse",
            on_this_day_window_days=14,
        )
        self.assertTrue(info["fallback_diverse"])
        # 3 张应分别覆盖 3 个不同拍摄日期，而不是全部死磕 10-26
        self.assertEqual(len({p["md"] for p in chosen}), 3)

        # 原版 nearest_date 模式应仍然命中 10-26
        chosen_legacy, info_legacy = r73.choose_photos_for_today(
            items,
            today=dt.date(2026, 12, 13),
            count=2,
            memory_threshold=70.0,
            rng=random.Random(99),
            fallback_mode="nearest_date",
        )
        self.assertFalse(info_legacy["fallback_diverse"])
        self.assertEqual(info_legacy["used_md"], "10-26")
        self.assertTrue(all(p["md"] == "10-26" for p in chosen_legacy))


if __name__ == "__main__":
    unittest.main()
