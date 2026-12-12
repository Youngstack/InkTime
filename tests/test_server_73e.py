#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import datetime as dt
import importlib
import io
import json
import random
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

import render_daily_photo_73e as r73


def _make_photo(path: Path) -> None:
    img = Image.new("RGB", (1000, 750), (40, 120, 210))
    draw = ImageDraw.Draw(img)
    draw.rectangle((100, 200, 450, 600), fill=(210, 40, 40))
    draw.ellipse((600, 100, 850, 350), fill=(245, 220, 45))
    img.save(path, format="JPEG")


class TestServer73E(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.img_dir = self.root / "photos"
        self.img_dir.mkdir()
        self.out_dir = self.root / "output"
        self.db_path = self.root / "photos.db"

        self.photo_path = self.img_dir / "trip.jpg"
        _make_photo(self.photo_path)

        conn = sqlite3.connect(self.db_path)
        conn.execute(
            """
            CREATE TABLE photo_scores (
                path TEXT PRIMARY KEY,
                caption TEXT,
                type TEXT,
                memory_score REAL,
                beauty_score REAL,
                reason TEXT,
                exif_json TEXT,
                width INTEGER,
                height INTEGER,
                orientation TEXT,
                used_at TEXT,
                side_caption TEXT,
                exif_gps_lat REAL,
                exif_gps_lon REAL,
                exif_city TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO photo_scores VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(self.photo_path),
                "晴空下的一角",
                "风景",
                88.0,
                85.0,
                "构图明快",
                json.dumps({"datetime": "2023:12:12 09:00:00"}),
                1000,
                750,
                "landscape",
                "",
                "冬日晴空，刚好路过这片风。",
                25.033,
                121.565,
                "台北",
            ),
        )
        conn.commit()
        conn.close()

        # 先渲染 73e 产物
        r73.render_daily_batch(
            today=dt.date(2026, 12, 12),
            orientations=("landscape", "portrait"),
            count=1,
            palette_mode="calibrated",
            db_path=self.db_path,
            output_root=self.out_dir,
            rng=random.Random(1),
        )

        # 注入临时 config 模块供 server.py 加载
        fake_cfg = types.ModuleType("config")
        fake_cfg.DOWNLOAD_KEY = "testsecretkey"
        fake_cfg.DB_PATH = str(self.db_path)
        fake_cfg.IMAGE_DIR = str(self.img_dir)
        fake_cfg.BIN_OUTPUT_DIR = str(self.out_dir)
        fake_cfg.FLASK_HOST = "127.0.0.1"
        fake_cfg.FLASK_PORT = 8765
        fake_cfg.ENABLE_REVIEW_WEBUI = True
        fake_cfg.DAILY_PHOTO_QUANTITY = 5
        fake_cfg.MEMORY_THRESHOLD = 70.0
        fake_cfg.FONT_PATH = ""
        fake_cfg.E6_DEFAULT_ORIENTATION = "landscape"
        fake_cfg.E6_RENDER_ORIENTATIONS = ["landscape", "portrait"]
        fake_cfg.E6_PALETTE_MODE = "calibrated"
        fake_cfg.E6_SATURATION = 1.2
        fake_cfg.E6_CONTRAST = 1.05
        fake_cfg.E6_SHARPNESS = 1.1
        fake_cfg.E6_CROP_MODE = "cover"

        self._old_cfg = sys.modules.get("config")
        sys.modules["config"] = fake_cfg
        for mod_name in ("render_daily_photo", "render_daily_photo_73e", "server"):
            if mod_name in sys.modules:
                del sys.modules[mod_name]

        self.server = importlib.import_module("server")
        self.client = self.server.app.test_client()

    def tearDown(self) -> None:
        if self._old_cfg is None:
            sys.modules.pop("config", None)
        else:
            sys.modules["config"] = self._old_cfg
        self.tmp.cleanup()

    def test_73e_download_routes_and_auth(self) -> None:
        # 错误 key 返回 404
        self.assertEqual(self.client.get("/static/inktime/wrongkey/73e/meta.json").status_code, 404)
        self.assertEqual(self.client.get("/static/inktime/wrongkey/73e/landscape/photo_0.bin").status_code, 404)

        # 非法方向返回 404
        self.assertEqual(self.client.get("/static/inktime/testsecretkey/73e/square/photo_0.bin").status_code, 404)

        # 正常拉取 meta.json
        resp = self.client.get("/static/inktime/testsecretkey/73e/meta.json")
        self.assertEqual(resp.status_code, 200)
        meta = json.loads(resp.data.decode("utf-8"))
        self.assertEqual(meta["count"], 1)
        self.assertEqual(meta["orientations"], ["landscape", "portrait"])

        # 拉取横屏与竖屏 BIN & PNG
        for orient, expected_size in (("landscape", (800, 480)), ("portrait", (480, 800))):
            r_bin = self.client.get(f"/static/inktime/testsecretkey/73e/{orient}/photo_0.bin")
            self.assertEqual(r_bin.status_code, 200)
            self.assertEqual(len(r_bin.data), 192000)

            r_latest = self.client.get(f"/static/inktime/testsecretkey/73e/{orient}/latest.bin")
            self.assertEqual(r_latest.status_code, 200)
            self.assertEqual(r_latest.data, r_bin.data)

            r_png = self.client.get(f"/static/inktime/testsecretkey/73e/{orient}/photo_0.png")
            self.assertEqual(r_png.status_code, 200)
            img = Image.open(io.BytesIO(r_png.data))
            self.assertEqual(img.size, expected_size)

    def test_sim_render_modes(self) -> None:
        # 横屏 E6 模拟
        r1 = self.client.get("/sim_render?img=/images/trip.jpg&mode=73e_landscape")
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(Image.open(io.BytesIO(r1.data)).size, (800, 480))

        # 竖屏 E6 模拟
        r2 = self.client.get("/sim_render?img=/images/trip.jpg&mode=73e_portrait")
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(Image.open(io.BytesIO(r2.data)).size, (480, 800))

        # /sim 页面包含模式切换器
        r_sim = self.client.get("/sim?img=/images/trip.jpg")
        self.assertEqual(r_sim.status_code, 200)
        html_body = r_sim.data.decode("utf-8")
        self.assertIn("simModeSelect", html_body)
        self.assertIn("73e_landscape", html_body)
        self.assertIn("73e_portrait", html_body)


if __name__ == "__main__":
    unittest.main()
