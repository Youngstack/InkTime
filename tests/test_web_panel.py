#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import datetime as dt
import http.server
import json
import random
import socketserver
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

import render_daily_photo_73e as r73
from rpi_photopainter.config_store import load_client_config, save_client_config
from rpi_photopainter.web_panel import create_app


def _make_photo(path: Path, color=(30, 120, 210)) -> None:
    img = Image.new("RGB", (800, 600), color)
    draw = ImageDraw.Draw(img)
    draw.rectangle((100, 120, 420, 460), fill=(210, 40, 40))
    draw.ellipse((520, 80, 720, 280), fill=(245, 225, 45))
    img.save(path, format="JPEG")


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        pass


class TestWebPanel(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

        p1 = self.root / "a.jpg"
        p2 = self.root / "b.jpg"
        _make_photo(p1, (35, 115, 215))
        _make_photo(p2, (35, 155, 70))

        db_path = self.root / "photos.db"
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
            "INSERT INTO photo_scores VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (str(p1), json.dumps({"datetime": "2022:12:12 09:00:00"}), "海风吹过堤岸", 92.0, 25.03, 121.56, "台北"),
                (str(p2), json.dumps({"datetime": "2023:12:12 17:00:00"}), "山谷里的黄昏", 89.0, 22.54, 114.05, "深圳"),
            ],
        )
        conn.commit()
        conn.close()

        self.key = "panelkey99"
        web_root = self.root / "web"
        out_root = web_root / "static" / "inktime" / self.key
        out_root.mkdir(parents=True)
        r73.render_daily_batch(
            today=dt.date(2026, 12, 12),
            orientations=("landscape", "portrait"),
            count=2,
            palette_mode="calibrated",
            db_path=db_path,
            output_root=out_root,
            rng=random.Random(11),
        )

        handler = lambda *a, **kw: _QuietHandler(*a, directory=str(web_root), **kw)
        self.httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

        self.cfg_path = self.root / "client" / "client_config.json"
        save_client_config(
            {
                "server_url": f"http://127.0.0.1:{self.port}",
                "download_key": self.key,
                "orientation": "landscape",
                "rotate_180": False,
                "selection_mode": "sequential",
                "daily_photo_quantity": 2,
                "http_timeout_sec": 5.0,
                "http_retries": 1,
                "skip_unchanged": True,
                "cache_dir": "./cache",
                "state_path": "./state.json",
                "lock_path": str(self.root / "panel.lock"),
                "simulate": True,
                "ups": {"enabled": False},
                "rtc": {"enabled": False},
            },
            self.cfg_path,
        )

        self.app = create_app(config_path=self.cfg_path, simulate_override=True)
        self.client = self.app.test_client()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def test_panel_ui_and_actions(self) -> None:
        # 1) 首页 HTML 可访问
        r_home = self.client.get("/")
        self.assertEqual(r_home.status_code, 200)
        self.assertIn("一键切换横/竖屏", r_home.data.decode("utf-8"))

        # 2) 首次刷新
        r_ref = self.client.post("/api/refresh", json={"index": 0, "force": True})
        self.assertEqual(r_ref.status_code, 200)
        self.assertEqual(r_ref.get_json()["orientation"], "landscape")

        # 3) 预览图可访问
        r_img = self.client.get("/api/preview.png")
        self.assertEqual(r_img.status_code, 200)
        self.assertEqual(r_img.mimetype, "image/png")

        # 4) 一键切换横竖屏 -> portrait
        r_tog = self.client.post("/api/toggle-orientation", json={})
        self.assertEqual(r_tog.status_code, 200)
        self.assertEqual(r_tog.get_json()["orientation"], "portrait")
        self.assertEqual(load_client_config(self.cfg_path)["orientation"], "portrait")

        # 5) 一键翻转 180°
        r_rot = self.client.post("/api/toggle-rotate180", json={})
        self.assertEqual(r_rot.status_code, 200)
        self.assertTrue(r_rot.get_json()["rotate_180"])

        # 6) 换下一张
        r_next = self.client.post("/api/next", json={})
        self.assertEqual(r_next.status_code, 200)
        self.assertEqual(r_next.get_json()["index"], 1)

        # 7) 在线保存配置
        r_cfg = self.client.post("/api/config", json={"selection_mode": "random"})
        self.assertEqual(r_cfg.status_code, 200)
        self.assertEqual(load_client_config(self.cfg_path)["selection_mode"], "random")

        # 8) 状态接口包含 UPS/RTC 与最新状态
        r_st = self.client.get("/api/status")
        self.assertEqual(r_st.status_code, 200)
        st = r_st.get_json()
        self.assertEqual(st["orientation"], "portrait")
        self.assertTrue(st["rotate_180"])
        self.assertIn("ups", st)
        self.assertIn("rtc", st)


if __name__ == "__main__":
    unittest.main()
