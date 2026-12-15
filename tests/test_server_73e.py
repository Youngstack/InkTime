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
        for mod_name in ("legacy.render_daily_photo", "render_daily_photo_73e", "server"):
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

    def test_73e_random_photo_on_demand_and_dedup(self) -> None:
        # 往库里再插入 2 张照片（含一张无 EXIF 日期的照片），总共 3 张
        p2 = self.img_dir / "trip2.jpg"
        p3 = self.img_dir / "trip3.jpg"
        _make_photo(p2)
        _make_photo(p3)
        conn = sqlite3.connect(self.db_path)
        conn.executemany(
            "INSERT INTO photo_scores VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (str(p2), "山间小路", "旅行", 76.0, 80.0, "清新", json.dumps({"datetime": "2024:05:01 10:00:00"}), 1000, 750, "landscape", "", "山风掠过树梢。", None, None, "杭州"),
                (str(p3), "无日期老图", "日常", 65.0, 75.0, "自然", None, 1000, 750, "landscape", "", "没有日期也值得被想起。", None, None, ""),
            ],
        )
        conn.commit()
        conn.close()

        # 错误 key 返回 404
        self.assertEqual(self.client.post("/static/inktime/wrongkey/73e/random", json={}).status_code, 404)

        # 连续抽 3 次，每次排除已抽过的 photo_id，应精确覆盖全部 3 张不重复
        seen = []
        for _ in range(3):
            resp = self.client.post("/static/inktime/testsecretkey/73e/random", json={"exclude": seen})
            self.assertEqual(resp.status_code, 200)
            data = resp.get_json()
            self.assertEqual(data["total_library"], 3)
            self.assertNotIn(data["photo_id"], seen)
            seen.append(data["photo_id"])
        self.assertEqual(len(set(seen)), 3)

        # 第 4 次（全库都排除时）应开启新一轮且至少避开刚刚最后一张
        r4 = self.client.post("/static/inktime/testsecretkey/73e/random", json={"exclude": seen})
        self.assertEqual(r4.status_code, 200)
        self.assertNotEqual(r4.get_json()["photo_id"], seen[-1])

        # 验证横/竖屏 random.bin、random.png 与 random_meta.json 都已生成且可下载
        r_meta = self.client.get("/static/inktime/testsecretkey/73e/random_meta.json")
        self.assertEqual(r_meta.status_code, 200)
        self.assertEqual(json.loads(r_meta.data.decode("utf-8"))["photo_id"], r4.get_json()["photo_id"])

        for orient, expected_size in (("landscape", (800, 480)), ("portrait", (480, 800))):
            rb = self.client.get(f"/static/inktime/testsecretkey/73e/{orient}/random.bin")
            self.assertEqual(rb.status_code, 200)
            self.assertEqual(len(rb.data), 192000)

            rp = self.client.get(f"/static/inktime/testsecretkey/73e/{orient}/random.png")
            self.assertEqual(rp.status_code, 200)
            self.assertEqual(Image.open(io.BytesIO(rp.data)).size, expected_size)

    def test_73e_analyze_routes_auth_and_status(self) -> None:
        self.assertEqual(self.client.get("/static/inktime/wrongkey/73e/analyze/status").status_code, 404)
        self.assertEqual(self.client.post("/static/inktime/wrongkey/73e/analyze/start", json={}).status_code, 404)

        r_st = self.client.get("/static/inktime/testsecretkey/73e/analyze/status")
        self.assertEqual(r_st.status_code, 200)
        data = r_st.get_json()
        self.assertEqual(data["status"], "idle")
        self.assertEqual(data["db_analyzed_count"], 1)

    def test_healthz_and_stats_routes(self) -> None:
        r_hz = self.client.get("/healthz")
        self.assertEqual(r_hz.status_code, 200)
        self.assertTrue(r_hz.get_json()["ok"])

        self.assertEqual(self.client.get("/static/inktime/wrongkey/73e/stats").status_code, 404)
        r_stats = self.client.get("/static/inktime/testsecretkey/73e/stats")
        self.assertEqual(r_stats.status_code, 200)
        st = r_stats.get_json()
        self.assertTrue(st["ok"])
        self.assertEqual(st["db_analyzed_count"], 1)
        self.assertEqual(st["daily_count"], 1)
        self.assertEqual(st["daily_target_date"], "2026-12-12")

    def test_device_report_upload_and_dashboard_page(self) -> None:
        # 错误 key 拒绝
        self.assertEqual(self.client.post("/static/inktime/wrongkey/73e/device/report", json={}).status_code, 404)

        sample = {
            "reported_at": "2026-12-14T08:00:00+08:00",
            "event": "scheduled_refresh",
            "hostname": "inktime",
            "ups": {"available": True, "percent": 76.5, "bus_voltage_v": 3.98, "current_ma": -210.0, "power_state": "discharging"},
            "system": {"wifi_ssid": "Home24G", "wifi_signal_dbm": -54, "cpu_temp_c": 46.2, "uptime_human": "5小时 10分"},
            "client_state": {"last_refresh_at": "2026-12-14T08:00:35", "last_source": "server", "last_error": ""},
            "logs": {"journal": ["刷屏完成"], "kernel": []},
        }
        r_post = self.client.post("/static/inktime/testsecretkey/73e/device/report", json=sample)
        self.assertEqual(r_post.status_code, 200)
        self.assertTrue(r_post.get_json()["ok"])

        r_latest = self.client.get("/static/inktime/testsecretkey/73e/device/latest")
        self.assertEqual(r_latest.status_code, 200)
        body = r_latest.get_json()
        self.assertTrue(body["has_report"])
        self.assertTrue(body["online"])
        self.assertEqual(body["latest"]["hostname"], "inktime")
        self.assertEqual(len(body["history"]), 1)

        r_page = self.client.get("/device")
        self.assertEqual(r_page.status_code, 200)
        self.assertIn("远程诊断与日志中心", r_page.data.decode("utf-8"))

    def test_typography_settings_save_preview_and_reset(self) -> None:
        from io import BytesIO
        from PIL import Image

        # 鉴权校验：错误口令必须 404
        self.assertEqual(self.client.get("/static/inktime/wrongkey/73e/typography").status_code, 404)
        self.assertEqual(self.client.post("/static/inktime/wrongkey/73e/typography", json={}).status_code, 404)
        self.assertEqual(self.client.get("/static/inktime/wrongkey/73e/typography/preview.png").status_code, 404)

        # 1) 读取默认友好配置清单
        r_get = self.client.get("/static/inktime/testsecretkey/73e/typography")
        self.assertEqual(r_get.status_code, 200)
        data = r_get.get_json()
        self.assertTrue(data["ok"])
        self.assertFalse(data["customized"])
        self.assertEqual(data["settings"]["style_preset"], "legacy")
        self.assertGreaterEqual(len(data["style_presets"]), 5)
        self.assertGreaterEqual(len(data["fonts"]), 1)

        # 2) 实时预览 1x 与 2x 最近邻放大图
        r_prev1 = self.client.get(
            "/static/inktime/testsecretkey/73e/typography/preview.png?style_preset=sharp_mono&size_preset=large&date_color=red&zoom=1"
        )
        self.assertEqual(r_prev1.status_code, 200)
        img1 = Image.open(BytesIO(r_prev1.data))
        self.assertEqual(img1.size, (800, 94))

        r_prev2 = self.client.get(
            "/static/inktime/testsecretkey/73e/typography/preview.png?style_preset=balanced_hd&weight_level=standard&zoom=2"
        )
        self.assertEqual(r_prev2.status_code, 200)
        img2 = Image.open(BytesIO(r_prev2.data))
        self.assertEqual(img2.size, (1600, 168))

        # 3) 保存新风格并触发重渲染
        r_save = self.client.post(
            "/static/inktime/testsecretkey/73e/typography",
            json={
                "style_preset": "sharp_mono",
                "weight_level": "standard",
                "size_preset": "large",
                "caption_font": "auto",
                "meta_font": "same",
                "date_color": "blue",
                "rerender": True,
            },
        )
        self.assertEqual(r_save.status_code, 200)
        saved = r_save.get_json()
        self.assertTrue(saved["ok"])
        self.assertTrue(saved["rerendered"])
        self.assertEqual(saved["settings"]["style_preset"], "sharp_mono")
        self.assertEqual(saved["settings"]["size_preset"], "large")

        # 持久化生效
        r_get2 = self.client.get("/static/inktime/testsecretkey/73e/typography")
        self.assertTrue(r_get2.get_json()["customized"])
        self.assertEqual(r_get2.get_json()["settings"]["date_color"], "blue")

        # 4) 一键恢复旧版默认
        r_reset = self.client.post(
            "/static/inktime/testsecretkey/73e/typography",
            json={"reset": True, "rerender": True},
        )
        self.assertEqual(r_reset.status_code, 200)
        self.assertTrue(r_reset.get_json()["reset"])
        r_get3 = self.client.get("/static/inktime/testsecretkey/73e/typography")
        self.assertFalse(r_get3.get_json()["customized"])
        self.assertEqual(r_get3.get_json()["settings"]["style_preset"], "legacy")


if __name__ == "__main__":
    unittest.main()
