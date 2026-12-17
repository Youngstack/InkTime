#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import base64
import datetime as dt
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

import art_stylizer as art
import render_daily_photo_73e as rdp
import weather_curator as wc


def _make_sample_scene(path: Path, bg=(120, 180, 235), fg=(215, 65, 45)) -> Path:
    img = Image.new("RGB", (600, 400), bg)
    d = ImageDraw.Draw(img)
    d.ellipse([420, 30, 520, 130], fill=(245, 210, 55))
    d.polygon([(0, 400), (220, 160), (480, 400)], fill=(45, 135, 72))
    d.rectangle([140, 220, 290, 380], fill=fg)
    img.save(path, format="JPEG", quality=92)
    return path


def _create_rich_test_db(tmp: Path) -> Path:
    db_path = tmp / "photos.db"
    conn = sqlite3.connect(db_path)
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
            exif_gps_lat REAL,
            exif_gps_lon REAL,
            side_caption TEXT,
            exif_city TEXT
        )
        """
    )

    p_rain = _make_sample_scene(tmp / "museum_rain.jpg", bg=(70, 85, 110), fg=(210, 150, 75))
    p_sun = _make_sample_scene(tmp / "spring_flowers.jpg", bg=(125, 195, 245), fg=(235, 90, 120))
    p_snow = _make_sample_scene(tmp / "winter_snow.jpg", bg=(235, 240, 248), fg=(60, 90, 150))

    rows = [
        (
            str(p_rain),
            "这是一张在上海博物馆室内展馆拍摄的照片，柔和暖光照亮精致文物展柜，氛围静谧温暖。",
            "旅行/展览",
            80.0,
            82.0,
            "室内展馆",
            json.dumps({"datetime": "2024:07:20 15:10:00"}),
            31.23,
            121.47,
            "雨天最适合躲进博物馆里听时间说话。",
            "上海",
        ),
        (
            str(p_sun),
            "户外晴朗蓝天下盛开的大片春日花海，阳光明媚，绿意清新自然。",
            "风景/日常",
            80.0,
            82.0,
            "春日晴天",
            json.dumps({"datetime": "2025:03:22 10:30:00"}),
            31.23,
            121.47,
            "阳光太好，连风都舍不得吹散花影。",
            "上海",
        ),
        (
            str(p_snow),
            "冬日洁白雪景中的温暖咖啡馆窗口，灯光柔和。",
            "风景/美食",
            78.0,
            80.0,
            "冬日雪景",
            json.dumps({"datetime": "2024:12:20 17:00:00"}),
            39.90,
            116.40,
            "窗外落雪，杯里还有余温。",
            "北京",
        ),
    ]
    conn.executemany("INSERT INTO photo_scores VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()
    return db_path


class TestArtStylizer(unittest.TestCase):
    def test_local_styles_preserve_size_and_valid_e6_output(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            img_path = _make_sample_scene(tmp / "scene.jpg")
            item = {
                "photo_id": "abc123456789",
                "path": str(img_path),
                "date": "2025-03-22",
                "side": "枝头开得太密，连风走过时都得侧着身子。",
                "city": "上海",
            }
            for style in ("none", "risograph", "ukiyoe", "pop_comic"):
                meta_out = {}
                indexed = rdp.render_e6_indexed(
                    item,
                    orientation="landscape",
                    creative_settings={
                        "art_style": style,
                        "art_engine": "local",
                        "art_intensity": "medium",
                        "art_ukiyoe_seal": True,
                    },
                    weather_badge="上海 小雨 9~13°C",
                    art_meta_out=meta_out,
                )
                self.assertEqual(indexed.size, (800, 480))
                self.assertEqual(indexed.mode, "P")
                raw = indexed.tobytes()
                self.assertTrue(all(b < 6 for b in raw))
                packed = rdp.pack_e6_4bpp(indexed)
                self.assertEqual(len(packed), rdp.EPD_4BPP_BYTES)
                if style != "none":
                    self.assertEqual(meta_out.get("actual_engine"), "local")

    def test_ai_engine_caches_and_falls_back_gracefully(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cache_dir = tmp / "art_cache"
            src = Image.new("RGB", (400, 240), (110, 170, 220))

            # 1) 模拟 Gemini API 返回 403（未开通计费），验证自动降级到本地引擎
            fake_err = mock.Mock(status_code=403, text="billing required")
            fake_err.json.return_value = {"error": {"message": "billing required"}}
            with mock.patch("art_stylizer.requests.post", return_value=fake_err):
                styled, meta = art.stylize_photo_for_e6(
                    src,
                    settings={"art_style": "ukiyoe", "art_engine": "ai", "art_intensity": "medium"},
                    photo_id="pid_001",
                    orientation="landscape",
                    cache_dir=cache_dir,
                    explicit_api_key="fake_key",
                    allow_ai_call=True,
                )
                self.assertEqual(styled.size, (400, 240))
                self.assertEqual(meta["actual_engine"], "local")
                self.assertIn("403", meta["fallback_reason"])

            # 2) 模拟 Gemini 返回有效 PNG，验证写入缓存 & 第二次直接命中缓存（不重复调用 API）
            ai_img = Image.new("RGB", (400, 240), (220, 60, 40))
            buf = io.BytesIO()
            ai_img.save(buf, format="PNG")
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            fake_ok = mock.Mock(status_code=200)
            fake_ok.json.return_value = {
                "candidates": [
                    {"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": b64}}]}}
                ]
            }
            with mock.patch("art_stylizer.requests.post", return_value=fake_ok) as m_post:
                styled1, meta1 = art.stylize_photo_for_e6(
                    src,
                    settings={"art_style": "risograph", "art_engine": "ai", "art_ai_daily_limit": 2},
                    photo_id="pid_002",
                    orientation="landscape",
                    cache_dir=cache_dir,
                    explicit_api_key="fake_key",
                    allow_ai_call=True,
                )
                self.assertEqual(meta1["actual_engine"], "ai")
                self.assertFalse(meta1["cache_hit"])
                self.assertEqual(m_post.call_count, 1)

                styled2, meta2 = art.stylize_photo_for_e6(
                    src,
                    settings={"art_style": "risograph", "art_engine": "ai", "art_ai_daily_limit": 2},
                    photo_id="pid_002",
                    orientation="landscape",
                    cache_dir=cache_dir,
                    explicit_api_key="fake_key",
                    allow_ai_call=True,
                )
                self.assertEqual(meta2["actual_engine"], "ai")
                self.assertTrue(meta2["cache_hit"])
                self.assertEqual(m_post.call_count, 1)  # 第二次命中缓存，不再请求 API
                stats = art.get_art_cache_stats(cache_dir)
                self.assertEqual(stats["cached_images"], 1)
                self.assertEqual(stats["ai_used_today"], 1)

    def test_creative_settings_persistence_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "creative_settings.json"
            saved = art.save_creative_settings(
                p,
                {
                    "art_style": "risograph",
                    "art_engine": "ai",
                    "art_intensity": "strong",
                    "art_ai_daily_limit": 99,  # 应被夹紧到 10
                    "weather_enabled": True,
                    "weather_city": "杭州",
                    "weather_ai_rerank": False,
                },
            )
            self.assertEqual(saved["art_ai_daily_limit"], 10)
            loaded = art.load_creative_settings(p)
            self.assertEqual(loaded, saved)


class TestWeatherCurator(unittest.TestCase):
    def test_rainy_vs_sunny_photo_selection(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            db_path = _create_rich_test_db(tmp)
            items = rdp.load_sim_rows(db_path)

            rainy_weather = {
                "city": "上海",
                "condition": "小雨",
                "mood": "rainy",
                "temp_min": 8.0,
                "temp_max": 12.0,
                "temp_feel": "cold",
                "season": "autumn",
                "season_zh": "秋日",
                "is_weekend": False,
                "badge": "上海 小雨 8~12°C",
                "theme_label": "雨日惬意 · 室内展馆与温暖光影",
            }
            chosen_rain, info_rain = wc.choose_photos_with_weather(
                items,
                today=dt.date(2026, 10, 15),
                weather=rainy_weather,
                count=2,
                use_ai_rerank=False,
            )
            self.assertTrue(info_rain["weather_curated"])
            self.assertIn("museum_rain.jpg", chosen_rain[0]["path"])

            sunny_weather = {
                "city": "上海",
                "condition": "晴",
                "mood": "sunny",
                "temp_min": 16.0,
                "temp_max": 23.0,
                "temp_feel": "mild",
                "season": "spring",
                "season_zh": "春日",
                "is_weekend": False,
                "badge": "上海 晴 16~23°C",
                "theme_label": "阳光明媚 · 户外风景与鲜花",
            }
            chosen_sun, _ = wc.choose_photos_with_weather(
                items,
                today=dt.date(2026, 4, 1),
                weather=sunny_weather,
                count=2,
                use_ai_rerank=False,
            )
            self.assertIn("spring_flowers.jpg", chosen_sun[0]["path"])

    def test_fetch_weather_snapshot_caches_response(self):
        with tempfile.TemporaryDirectory() as td:
            cache_path = Path(td) / "weather_cache.json"
            fake_resp = mock.Mock(status_code=200)
            fake_resp.raise_for_status.return_value = None
            fake_resp.json.return_value = {
                "current": {"temperature_2m": 11.2, "weather_code": 61, "wind_speed_10m": 8.0},
                "daily": {
                    "weather_code": [61],
                    "temperature_2m_min": [8.4],
                    "temperature_2m_max": [13.6],
                    "precipitation_probability_max": [80],
                },
            }
            with mock.patch("weather_curator.requests.get", return_value=fake_resp) as m_get:
                snap1 = wc.fetch_weather_snapshot("上海", cache_path=cache_path, today=dt.date(2026, 12, 17))
                self.assertIsNotNone(snap1)
                self.assertEqual(snap1["mood"], "rainy")
                self.assertEqual(snap1["badge"], "上海 小雨 8~14°C")
                self.assertFalse(snap1["from_cache"])
                self.assertEqual(m_get.call_count, 1)

                snap2 = wc.fetch_weather_snapshot("上海", cache_path=cache_path, today=dt.date(2026, 12, 17))
                self.assertTrue(snap2["from_cache"])
                self.assertEqual(m_get.call_count, 1)

    def test_render_daily_batch_with_creative_and_weather(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            db_path = _create_rich_test_db(tmp)
            out_root = tmp / "output"
            weather_snap = {
                "city": "上海",
                "condition": "小雨",
                "mood": "rainy",
                "temp_min": 9.0,
                "temp_max": 13.0,
                "temp_feel": "mild",
                "season": "autumn",
                "season_zh": "秋日",
                "is_weekend": False,
                "badge": "上海 小雨 9~13°C",
                "theme_label": "雨日惬意 · 室内展馆与温暖光影",
            }
            meta = rdp.render_daily_batch(
                today=dt.date(2026, 10, 15),
                orientations=("landscape",),
                count=2,
                db_path=db_path,
                output_root=out_root,
                creative_settings={
                    "art_style": "ukiyoe",
                    "art_engine": "local",
                    "art_intensity": "medium",
                    "art_ukiyoe_seal": True,
                    "weather_enabled": True,
                    "weather_city": "上海",
                    "weather_ai_rerank": False,
                    "weather_show_badge": True,
                },
                weather_snapshot=weather_snap,
            )
            self.assertEqual(meta["creative"]["art_style"], "ukiyoe")
            self.assertEqual(meta["creative"]["weather_badge"], "上海 小雨 9~13°C")
            self.assertTrue((out_root / "73e" / "landscape" / "photo_0.bin").is_file())
            self.assertEqual(
                (out_root / "73e" / "landscape" / "photo_0.bin").stat().st_size,
                rdp.EPD_4BPP_BYTES,
            )


class TestServerCreativeAPI(unittest.TestCase):
    def test_server_creative_endpoints(self):
        import importlib
        import sys
        import types

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            db_path = _create_rich_test_db(tmp)
            out_dir = tmp / "output"
            out_dir.mkdir(parents=True, exist_ok=True)
            key = "creative_test_key"

            fake_cfg = types.ModuleType("config")
            fake_cfg.DOWNLOAD_KEY = key
            fake_cfg.DB_PATH = str(db_path)
            fake_cfg.IMAGE_DIR = str(tmp)
            fake_cfg.BIN_OUTPUT_DIR = str(out_dir)
            fake_cfg.FLASK_HOST = "127.0.0.1"
            fake_cfg.FLASK_PORT = 8765
            fake_cfg.ENABLE_REVIEW_WEBUI = True
            fake_cfg.DAILY_PHOTO_QUANTITY = 3
            fake_cfg.MEMORY_THRESHOLD = 70.0
            fake_cfg.FONT_PATH = ""

            old_cfg = sys.modules.get("config")
            old_server = sys.modules.get("server")
            sys.modules["config"] = fake_cfg
            try:
                if "server" in sys.modules:
                    server = importlib.reload(sys.modules["server"])
                else:
                    server = importlib.import_module("server")

                tc = server.app.test_client()

                # GET config
                r_get = tc.get(f"/static/inktime/{key}/73e/creative")
                self.assertEqual(r_get.status_code, 200)
                body = r_get.get_json()
                self.assertTrue(body["ok"])
                self.assertIn("art_styles", body)
                self.assertEqual(body["settings"]["art_style"], "none")

                # GET preview PNG (Risograph)
                r_prev = tc.get(f"/static/inktime/{key}/73e/creative/preview.png?art_style=risograph&art_intensity=medium")
                self.assertEqual(r_prev.status_code, 200)
                self.assertEqual(r_prev.mimetype, "image/png")
                img = Image.open(io.BytesIO(r_prev.data))
                self.assertEqual(img.size, (800, 480))

                # POST save + rerender
                r_post = tc.post(
                    f"/static/inktime/{key}/73e/creative",
                    json={
                        "art_style": "ukiyoe",
                        "art_engine": "local",
                        "art_intensity": "medium",
                        "weather_enabled": False,
                        "rerender": True,
                    },
                )
                self.assertEqual(r_post.status_code, 200)
                saved_body = r_post.get_json()
                self.assertTrue(saved_body["ok"])
                self.assertTrue(saved_body["rerendered"])
                self.assertEqual(saved_body["settings"]["art_style"], "ukiyoe")
                self.assertTrue((tmp / "creative_settings.json").is_file())

                # POST reset
                r_rst = tc.post(
                    f"/static/inktime/{key}/73e/creative",
                    json={"reset": True, "rerender": False},
                )
                self.assertEqual(r_rst.status_code, 200)
                self.assertFalse((tmp / "creative_settings.json").exists())
            finally:
                if old_cfg is not None:
                    sys.modules["config"] = old_cfg
                else:
                    sys.modules.pop("config", None)
                if old_server is not None:
                    sys.modules["server"] = old_server
                else:
                    sys.modules.pop("server", None)


if __name__ == "__main__":
    unittest.main()
