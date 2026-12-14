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
from rpi_photopainter.inktime_client import InkTimePhotoPainterClient


def _make_photo(path: Path, bg=(40, 120, 210), fg=(220, 50, 40)) -> None:
    img = Image.new("RGB", (900, 600), bg)
    draw = ImageDraw.Draw(img)
    draw.rectangle((120, 100, 420, 460), fill=fg)
    draw.ellipse((550, 120, 780, 350), fill=(245, 225, 50))
    img.save(path, format="JPEG")


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        pass


class TestRpiClientE2E(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

        # 1) 构造 2 张照片 + SQLite DB
        img1 = self.root / "p1.jpg"
        img2 = self.root / "p2.jpg"
        _make_photo(img1, (30, 110, 210), (210, 40, 40))
        _make_photo(img2, (40, 160, 70), (240, 190, 30))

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
                (str(img1), json.dumps({"datetime": "2022:12:12 08:00:00"}), "第一张冬日回忆", 95.0, 25.03, 121.56, "台北"),
                (str(img2), json.dumps({"datetime": "2023:12:12 16:30:00"}), "第二张草地微风", 91.0, 22.54, 114.05, "深圳"),
            ],
        )
        conn.commit()
        conn.close()

        # 2) 按服务端路径结构 /static/inktime/<key>/73e/... 渲染输出
        self.key = "mykey123"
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
            rng=random.Random(7),
        )

        # 3) 启动临时 HTTP 服务模拟 InkTime server.py
        handler = lambda *a, **kw: _QuietHandler(*a, directory=str(web_root), **kw)
        self.httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

        # 4) 写入客户端配置（默认横屏 + 仿真模式）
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
                "lock_path": str(self.root / "epd.lock"),
                "simulate": True,
            },
            self.cfg_path,
        )

    def tearDown(self) -> None:
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
        self.tmp.cleanup()

    def test_full_cs_flow_orientation_toggle_and_offline_cache(self) -> None:
        client = InkTimePhotoPainterClient(self.cfg_path)

        # 1) 首次刷新（默认横屏，index 0）
        r1 = client.refresh(index=0)
        self.assertTrue(r1["refreshed"])
        self.assertEqual(r1["orientation"], "landscape")
        self.assertEqual(r1["source"], "server")
        self.assertEqual(r1["index"], 0)

        # 2) 同图再次刷新应被 SHA-256 哈希去重跳过
        r2 = client.refresh(index=0)
        self.assertFalse(r2["refreshed"])
        self.assertTrue(r2["skipped_unchanged"])

        # 3) 切换下一张（index 1）
        r3 = client.next_photo()
        self.assertTrue(r3["refreshed"])
        self.assertEqual(r3["index"], 1)

        # 4) 一键切换横竖屏（landscape -> portrait），应持久化并保持 index 1 立即刷屏
        r4 = client.toggle_orientation(refresh_now=True)
        self.assertTrue(r4["refreshed"])
        self.assertEqual(r4["orientation"], "portrait")
        self.assertEqual(r4["index"], 1)
        self.assertEqual(load_client_config(self.cfg_path)["orientation"], "portrait")

        # 5) 一键翻转 180°
        r5 = client.toggle_rotate_180(refresh_now=True)
        self.assertTrue(r5["refreshed"])
        self.assertTrue(r5["rotate_180"])
        self.assertTrue(load_client_config(self.cfg_path)["rotate_180"])

        # 6) 断网离线兜底测试：关闭服务端，强制刷新应自动命中本地缓存
        self.httpd.shutdown()
        self.httpd.server_close()
        self.httpd = None

        r6 = client.refresh(index=1, force=True)
        self.assertTrue(r6["refreshed"])
        self.assertEqual(r6["source"], "cache")
        self.assertEqual(r6["orientation"], "portrait")

    def test_low_battery_guard_skips_non_forced_refresh(self) -> None:
        from unittest.mock import patch
        from rpi_photopainter.hardware.ups_ina219 import UPSReading

        low_reading = UPSReading(
            available=True,
            bus_voltage_v=3.38,
            shunt_voltage_mv=-25.0,
            current_ma=-240.0,
            power_w=0.81,
            percent=11.0,
            is_charging=False,
            power_state="discharging",
        )
        client = InkTimePhotoPainterClient(self.cfg_path)
        with patch("rpi_photopainter.hardware.read_ups_status", return_value=low_reading):
            r_skip = client.refresh(index=0, force=False)
            self.assertFalse(r_skip["refreshed"])
            self.assertTrue(r_skip["skipped_low_battery"])

            # force=True 应允许人工强制刷新
            r_force = client.refresh(index=0, force=True)
            self.assertTrue(r_force["refreshed"])


if __name__ == "__main__":
    unittest.main()
