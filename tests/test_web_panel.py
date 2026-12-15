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
    db_path: Path
    out_root: Path
    expected_random_path: str
    expected_analyze_prefix: str
    analyze_state: dict

    def log_message(self, format, *args):  # noqa: A002
        pass

    def _send_json(self, code: int, data: dict) -> None:
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):  # noqa: N802
        if self.path == f"{self.expected_analyze_prefix}/status":
            self._send_json(200, self.analyze_state)
            return
        super().do_GET()

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        body = json.loads(raw.decode("utf-8") or "{}")

        if self.path == f"{self.expected_analyze_prefix}/start":
            self.analyze_state.update(
                {
                    "status": "running",
                    "phase": "正在 AI 分析新增照片（共 2 张）...",
                    "concurrency": int(body.get("concurrency", 2)),
                    "auto_render": bool(body.get("auto_render", True)),
                    "batch_total": 2,
                    "batch_done": 1,
                    "percent": 50.0,
                }
            )
            self._send_json(200, {"started": True, **self.analyze_state})
            return

        if self.path == f"{self.expected_analyze_prefix}/cancel":
            self.analyze_state.update({"status": "canceled", "phase": "任务已手动停止"})
            self._send_json(200, self.analyze_state)
            return

        if self.path != self.expected_random_path:
            self.send_error(404)
            return
        exclude = body.get("exclude") or []
        meta = r73.render_random_photo_on_demand(
            exclude_ids=exclude,
            orientations=("landscape", "portrait"),
            palette_mode="calibrated",
            db_path=self.db_path,
            output_root=self.out_root,
        )
        self._send_json(200, meta)


class TestWebPanel(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

        p1 = self.root / "a.jpg"
        p2 = self.root / "b.jpg"
        p3 = self.root / "c.jpg"
        _make_photo(p1, (35, 115, 215))
        _make_photo(p2, (35, 155, 70))
        _make_photo(p3, (180, 70, 50))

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
                (str(p3), json.dumps({"datetime": "2024:03:22 14:00:00"}), "春日紫花漫山", 68.0, 31.23, 121.47, "上海"),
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

        class _BoundHandler(_QuietHandler):
            pass

        _BoundHandler.db_path = db_path
        _BoundHandler.out_root = out_root
        _BoundHandler.expected_random_path = f"/static/inktime/{self.key}/73e/random"
        _BoundHandler.expected_analyze_prefix = f"/static/inktime/{self.key}/73e/analyze"
        _BoundHandler.analyze_state = {
            "status": "idle",
            "phase": "空闲",
            "db_analyzed_count": 3,
            "percent": 0.0,
            "logs": [],
        }

        handler = lambda *a, **kw: _BoundHandler(*a, directory=str(web_root), **kw)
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
        # 1) 首页 HTML 可访问且含全库随机按钮与手动分析照片卡片
        r_home = self.client.get("/")
        self.assertEqual(r_home.status_code, 200)
        html_txt = r_home.data.decode("utf-8")
        self.assertIn("一键切换横/竖屏", html_txt)
        self.assertIn("全库随机换一张", html_txt)
        self.assertIn("扫描并分析新照片", html_txt)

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

        # 6) 换下一张今日精选
        r_next = self.client.post("/api/next", json={})
        self.assertEqual(r_next.status_code, 200)
        self.assertEqual(r_next.get_json()["index"], 1)

        # 7) 全库随机抽片连续 3 次应覆盖全部 3 张不重复
        seen_ids = []
        for _ in range(3):
            r_rand = self.client.post("/api/random", json={})
            self.assertEqual(r_rand.status_code, 200)
            payload = r_rand.get_json()
            self.assertEqual(payload["mode"], "random")
            self.assertEqual(payload["total_library"], 3)
            self.assertNotIn(payload["photo_id"], seen_ids)
            seen_ids.append(payload["photo_id"])
        self.assertEqual(len(set(seen_ids)), 3)

        # 8) 随机模式下切换横竖屏与 180° 翻转应保持当前这张随机照片不跳回今日精选
        last_rand_id = seen_ids[-1]
        r_tog_rand = self.client.post("/api/toggle-orientation", json={})
        self.assertEqual(r_tog_rand.status_code, 200)
        self.assertEqual(r_tog_rand.get_json()["mode"], "random")
        self.assertEqual(r_tog_rand.get_json()["photo_id"], last_rand_id)
        self.assertEqual(r_tog_rand.get_json()["orientation"], "landscape")

        r_rot_rand = self.client.post("/api/toggle-rotate180", json={})
        self.assertEqual(r_rot_rand.status_code, 200)
        self.assertEqual(r_rot_rand.get_json()["mode"], "random")
        self.assertEqual(r_rot_rand.get_json()["photo_id"], last_rand_id)
        self.assertFalse(r_rot_rand.get_json()["rotate_180"])

        # 9) 手动触发服务端分析照片 + 查询进度 + 取消任务代理链路
        r_a0 = self.client.get("/api/analyze/status")
        self.assertEqual(r_a0.status_code, 200)
        self.assertEqual(r_a0.get_json()["status"], "idle")

        r_a1 = self.client.post("/api/analyze/start", json={"concurrency": 2, "auto_render": True})
        self.assertEqual(r_a1.status_code, 200)
        self.assertTrue(r_a1.get_json()["started"])
        self.assertEqual(r_a1.get_json()["status"], "running")
        self.assertEqual(r_a1.get_json()["percent"], 50.0)

        r_a2 = self.client.post("/api/analyze/cancel", json={})
        self.assertEqual(r_a2.status_code, 200)
        self.assertEqual(r_a2.get_json()["status"], "canceled")

        # 10) 在线保存配置（含 scheduled_mode 与低电跳过保护）
        r_cfg = self.client.post(
            "/api/config",
            json={"selection_mode": "random", "scheduled_mode": "random", "low_battery_skip_refresh": False},
        )
        self.assertEqual(r_cfg.status_code, 200)
        saved_cfg = load_client_config(self.cfg_path)
        self.assertEqual(saved_cfg["selection_mode"], "random")
        self.assertEqual(saved_cfg["scheduled_mode"], "random")
        self.assertFalse(saved_cfg["low_battery_skip_refresh"])

        # 11) 服务端健康查询与面板状态接口包含 system / UPS / RTC 与最新随机状态
        r_srv = self.client.get("/api/server-stats")
        self.assertEqual(r_srv.status_code, 200)
        self.assertIn("reachable", r_srv.get_json())

        r_st = self.client.get("/api/status")
        self.assertEqual(r_st.status_code, 200)
        st = r_st.get_json()
        self.assertEqual(st["orientation"], "landscape")
        self.assertFalse(st["rotate_180"])
        self.assertEqual(st["scheduled_mode"], "random")
        self.assertEqual(st["state"]["last_mode"], "random")
        self.assertEqual(st["state"]["last_photo_id"], last_rand_id)
        self.assertIn("ups", st)
        self.assertIn("rtc", st)
        self.assertIn("system", st)
        self.assertIn('id="cfgKey" type="password"', html_txt)
        self.assertIn("文字与字体样式（实时预览）", html_txt)
        self.assertIn("显示清晰度风格", html_txt)
        self.assertIn("保存并刷上相框", html_txt)
        self.assertIn("恢复旧版默认", html_txt)


if __name__ == "__main__":
    unittest.main()
