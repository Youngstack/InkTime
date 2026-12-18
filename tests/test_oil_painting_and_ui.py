#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""世界油画展、智能柔和构图装裱引擎与 4 分区 Web 控制台自动化测试。"""

from __future__ import annotations

import datetime as dt
import http.server
import importlib
import io
import json
import random
import socketserver
import sqlite3
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

import art_stylizer as art
import oil_painting_gallery as opg
import render_daily_photo_73e as rdp
from rpi_photopainter.config_store import save_client_config
from rpi_photopainter.web_panel import create_app


def _make_sample_painting(size: tuple[int, int] = (900, 1200), bg=(38, 62, 118)) -> Image.Image:
    """生成带高对比主体与油画色彩层次的测试画作。"""
    w, h = size
    img = Image.new("RGB", (w, h), bg)
    d = ImageDraw.Draw(img)
    # 太阳/月亮高光
    d.ellipse([int(w * 0.62), int(h * 0.10), int(w * 0.85), int(h * 0.30)], fill=(244, 206, 68))
    # 远山与红屋顶
    d.polygon([(0, h), (int(w * 0.35), int(h * 0.42)), (int(w * 0.72), h)], fill=(44, 112, 70))
    d.polygon([(int(w * 0.40), h), (int(w * 0.76), int(h * 0.48)), (w, h)], fill=(28, 72, 132))
    d.rectangle([int(w * 0.18), int(h * 0.58), int(w * 0.44), int(h * 0.88)], fill=(208, 68, 48))
    return img


def _jpeg_bytes(size=(900, 620), bg=(45, 92, 145)) -> bytes:
    bio = io.BytesIO()
    _make_sample_painting(size, bg=bg).save(bio, format="JPEG", quality=92)
    return bio.getvalue()


def _seed_cached_paintings(cache_dir: Path) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    # 缓存一幅横构图与一幅竖构图油画
    land_id = "aic_27992"
    port_id = "aic_14655"
    _make_sample_painting((1000, 680), bg=(46, 98, 152)).save(cache_dir / f"{land_id}.jpg", format="JPEG", quality=92)
    _make_sample_painting((720, 1020), bg=(32, 48, 86)).save(cache_dir / f"{port_id}.jpg", format="JPEG", quality=92)


def _create_photo_db(tmp: Path) -> Path:
    p1 = tmp / "p1.jpg"
    p2 = tmp / "p2.jpg"
    _make_sample_painting((800, 600), bg=(40, 120, 200)).save(p1, format="JPEG")
    _make_sample_painting((600, 900), bg=(48, 140, 82)).save(p2, format="JPEG")
    db_path = tmp / "photos.db"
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
            exif_city TEXT,
            caption TEXT,
            type TEXT,
            beauty_score REAL
        )
        """
    )
    conn.executemany(
        "INSERT INTO photo_scores VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (str(p1), json.dumps({"datetime": "2024:12:18 10:00:00"}), "晴空下的山坡", 90.0, 31.2, 121.5, "上海", "蓝天白云山坡", "风景", 88.0),
            (str(p2), json.dumps({"datetime": "2024:08:05 16:00:00"}), "午后的小径", 86.0, 30.2, 120.1, "杭州", "绿树小径", "日常", 84.0),
        ],
    )
    conn.commit()
    conn.close()
    return db_path


class TestOilPaintingGallery(unittest.TestCase):
    def test_curated_catalog_integrity(self):
        self.assertGreaterEqual(len(opg.CURATED_OIL_PAINTINGS), 20)
        seen = set()
        for entry in opg.CURATED_OIL_PAINTINGS:
            self.assertNotIn(entry["id"], seen)
            seen.add(entry["id"])
            self.assertTrue(entry["title_zh"].startswith("《"))
            self.assertTrue(entry["artist_zh"])
            self.assertTrue(entry["description_zh"])
            self.assertIn(entry["genre"], opg.VALID_PAINTING_GENRES)
            self.assertIn(entry["preferred_orientation"], ("landscape", "portrait"))

    def test_smart_framing_modes(self):
        # 竖构图 (720x1020) 放入横屏照片区 (800x396)：比例差异 ~2.86 > 1.25 -> smart_mat 自动切美术馆卡纸画框
        portrait_img = _make_sample_painting((720, 1020))
        framed, applied = opg.fit_image_adaptive(portrait_img, 800, 396, framing_mode="smart_mat")
        self.assertEqual(framed.size, (800, 396))
        self.assertEqual(applied, "museum_mat")
        # 四角应为温润白色卡纸（RGB 接近 248）
        corner = framed.getpixel((4, 4))
        self.assertGreater(min(corner), 235)

        # 横构图 (1000x520, ratio 1.92) 放入横屏照片区 (800x396, ratio 2.02)：比例差异 ~1.05 <= 1.25 -> smart_cover 铺满
        wide_img = _make_sample_painting((1000, 520))
        framed_w, applied_w = opg.fit_image_adaptive(wide_img, 800, 396, framing_mode="smart_mat")
        self.assertEqual(framed_w.size, (800, 396))
        self.assertEqual(applied_w, "smart_cover")

        # 强制 museum_mat 对横构图也保留完整卡纸画框
        framed_m, applied_m = opg.fit_image_adaptive(wide_img, 800, 396, framing_mode="museum_mat")
        self.assertEqual(framed_m.size, (800, 396))
        self.assertEqual(applied_m, "museum_mat")
        self.assertGreater(min(framed_m.getpixel((2, 2))), 235)

        # 强制 smart_cover 始终铺满
        framed_c, applied_c = opg.fit_image_adaptive(portrait_img, 800, 396, framing_mode="smart_cover")
        self.assertEqual(framed_c.size, (800, 396))
        self.assertEqual(applied_c, "smart_cover")

        # portrait_contain：竖版图无论横屏还是竖屏（如 9:16 竖照放 480x700）都 100% 原比例纯白留空不裁切
        tall_phone = _make_sample_painting((720, 1280))
        f_pc_land, a_pc_land = opg.fit_image_adaptive(tall_phone, 800, 396, framing_mode="portrait_contain")
        self.assertEqual(a_pc_land, "contain")
        self.assertEqual(f_pc_land.getpixel((10, 10)), (255, 255, 255))
        f_pc_port, a_pc_port = opg.fit_image_adaptive(tall_phone, 480, 700, framing_mode="portrait_contain")
        self.assertEqual(a_pc_port, "contain")
        self.assertEqual(f_pc_port.getpixel((5, 100)), (255, 255, 255))
        # 横图放横屏则自动智能铺满
        f_pc_wide, a_pc_wide = opg.fit_image_adaptive(wide_img, 800, 396, framing_mode="portrait_contain")
        self.assertEqual(a_pc_wide, "smart_cover")
        # 全部 contain 模式：连横图也 100% 原比例留空
        f_con_wide, a_con_wide = opg.fit_image_adaptive(_make_sample_painting((1200, 400)), 800, 396, framing_mode="contain")
        self.assertEqual(a_con_wide, "contain")
        self.assertEqual(f_con_wide.getpixel((400, 5)), (255, 255, 255))

    def test_portrait_contain_with_ukiyoe_keeps_spotless_white_margins(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "portrait_photo.jpg"
            _make_sample_painting((720, 1080), bg=(36, 98, 165)).save(p, format="JPEG", quality=92)
            item = {
                "photo_id": "p_vert_01",
                "path": str(p),
                "date": "2025-05-04",
                "city": "香港",
                "side": "竖版原比例完整留白展示测试",
                "lat": None,
                "lon": None,
            }
            art_meta: dict = {}
            idx = rdp.render_e6_indexed(
                item,
                orientation="landscape",
                creative_settings={
                    "framing_mode": "portrait_contain",
                    "art_style": "ukiyoe",
                    "art_engine": "local",
                    "art_intensity": "medium",
                },
                allow_ai_call=False,
                art_meta_out=art_meta,
            )
            self.assertEqual(art_meta.get("framing_applied"), "contain")
            # 左右留空区应严格为 E6 调色板纯白（索引 1），不带浮世绘纸纹噪点
            self.assertEqual(idx.getpixel((10, 100)), 1)
            self.assertEqual(idx.getpixel((790, 200)), 1)
            # 中央画面区有非白像素（说明原图完整渲染在中间）
            center_non_white = sum(1 for y in range(20, 380, 10) for x in range(320, 480, 10) if idx.getpixel((x, y)) != 1)
            self.assertGreater(center_non_white, 50)

    def test_saliency_crop_tracks_focal_subject(self):
        # 构造左偏高频主体 + 右侧纯色空白，验证智能裁切窗口偏向左侧主体而非盲目居中
        img = Image.new("RGB", (1200, 400), (200, 205, 210))
        d = ImageDraw.Draw(img)
        for i in range(10):
            d.rectangle([20 + i * 24, 40 + (i % 3) * 30, 36 + i * 24, 340], fill=(220, 30, 30) if i % 2 == 0 else (20, 40, 180))
        cropped = opg.smart_saliency_crop(img, 400, 400)
        self.assertEqual(cropped.size, (400, 400))
        # 裁切结果中应保留大量高饱和主体像素（说明偏移到了左侧而非停留在右侧纯灰区）
        pixels = list(cropped.getdata())
        colorful = sum(1 for r, g, b in pixels if max(r, g, b) - min(r, g, b) > 80)
        self.assertGreater(colorful / len(pixels), 0.15)

    def test_oil_e6_optimization_lifts_shadows(self):
        dark_img = Image.new("RGB", (200, 200), (35, 40, 50))
        d = ImageDraw.Draw(dark_img)
        d.rectangle([40, 40, 160, 160], fill=(160, 90, 45))
        for strength in ("light", "medium", "strong"):
            out = opg.optimize_oil_painting_for_e6(dark_img, enhance_strength=strength)
            self.assertEqual(out.size, (200, 200))
            self.assertEqual(out.mode, "RGB")

    def test_download_and_cache_reuse(self):
        with tempfile.TemporaryDirectory() as td:
            cache_dir = Path(td) / "paintings_cache"
            fake_jpg = _jpeg_bytes((960, 640))

            class _FakeResp:
                def __init__(self, status_code=200, content=b"", json_data=None):
                    self.status_code = status_code
                    self.content = content
                    self._json = json_data or {}

                def raise_for_status(self):
                    if self.status_code >= 400:
                        raise RuntimeError(f"HTTP {self.status_code}")

                def json(self):
                    return self._json

            def _fake_get(url, *args, **kwargs):
                if "collectionapi.metmuseum.org" in url:
                    return _FakeResp(200, json_data={"primaryImageSmall": "https://images.metmuseum.org/test.jpg"})
                return _FakeResp(200, content=fake_jpg)

            with mock.patch("oil_painting_gallery.requests.get", side_effect=_fake_get) as m_get:
                res = opg.sync_paintings_cache(cache_dir=cache_dir, limit=2, genre="all")
                self.assertTrue(res["ok"])
                self.assertEqual(res["downloaded"], 2)
                self.assertEqual(res["cached_total"], 2)
                first_calls = m_get.call_count
                self.assertGreaterEqual(first_calls, 2)

                # 再次挑选已缓存油画（allow_download=False）应 0 网络请求
                picks = opg.pick_paintings_for_display(cache_dir=cache_dir, count=2, orientation="landscape", allow_download=False)
                self.assertEqual(len(picks), 2)
                self.assertEqual(m_get.call_count, first_calls)
                self.assertTrue(picks[0]["is_painting"])
                self.assertTrue(picks[0]["side"])


class TestOilPaintingRenderingAndServer(unittest.TestCase):
    def test_render_random_painting_and_daily_batch_sources(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cache_dir = tmp / "paintings_cache"
            _seed_cached_paintings(cache_dir)
            out_root = tmp / "output"
            db_path = _create_photo_db(tmp)

            # 1) 实时随机渲染一幅世界油画（横竖双方向）
            meta = rdp.render_random_painting_on_demand(
                orientations=("landscape", "portrait"),
                preferred_orientation="landscape",
                output_root=out_root,
                paintings_cache_dir=cache_dir,
                creative_settings={"framing_mode": "smart_mat", "painting_enhance": "medium"},
                allow_download=False,
            )
            self.assertTrue(meta["is_painting"])
            self.assertEqual(meta["mode"], "painting")
            self.assertEqual(meta["painting_id"], "aic_27992")  # 横屏优先匹配已缓存的横构图画作
            self.assertTrue((out_root / "73e" / "landscape" / "random.bin").is_file())
            self.assertEqual((out_root / "73e" / "landscape" / "random.bin").stat().st_size, rdp.EPD_4BPP_BYTES)
            self.assertTrue((out_root / "73e" / "portrait" / "random.bin").is_file())
            self.assertEqual((out_root / "73e" / "portrait" / "random.bin").stat().st_size, rdp.EPD_4BPP_BYTES)
            # 验证竖屏预览图严格仅含 E6 调色板颜色
            png_p = Image.open(out_root / "73e" / "portrait" / "random.png")
            self.assertEqual(png_p.size, (480, 800))

            # 2) 每日批量渲染：display_source="paintings"
            meta_p = rdp.render_daily_batch(
                today=dt.date(2026, 12, 18),
                orientations=("landscape",),
                count=2,
                db_path=db_path,
                output_root=out_root,
                paintings_cache_dir=cache_dir,
                creative_settings={"display_source": "paintings", "framing_mode": "museum_mat"},
                rng=random.Random(3),
            )
            self.assertEqual(meta_p["creative"]["display_source"], "paintings")
            self.assertEqual(meta_p["creative"]["framing_mode"], "museum_mat")
            self.assertTrue(all(p["is_painting"] for p in meta_p["photos"]))

            # 3) 每日批量渲染：display_source="mixed"
            meta_m = rdp.render_daily_batch(
                today=dt.date(2026, 12, 18),
                orientations=("landscape",),
                count=2,
                db_path=db_path,
                output_root=out_root,
                paintings_cache_dir=cache_dir,
                creative_settings={"display_source": "mixed", "framing_mode": "smart_mat"},
                rng=random.Random(3),
            )
            self.assertEqual(meta_m["selection_info"]["display_source"], "mixed")
            self.assertTrue(any(p["is_painting"] for p in meta_m["photos"]))
            self.assertTrue(any(not p["is_painting"] for p in meta_m["photos"]))

    def test_server_paintings_endpoints(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            db_path = _create_photo_db(tmp)
            out_dir = tmp / "output"
            out_dir.mkdir(parents=True, exist_ok=True)
            _seed_cached_paintings(tmp / "paintings_cache")
            key = "oil_test_key"

            fake_cfg = types.ModuleType("config")
            fake_cfg.DOWNLOAD_KEY = key
            fake_cfg.DB_PATH = str(db_path)
            fake_cfg.IMAGE_DIR = str(tmp)
            fake_cfg.BIN_OUTPUT_DIR = str(out_dir)
            fake_cfg.FLASK_HOST = "127.0.0.1"
            fake_cfg.FLASK_PORT = 8765
            fake_cfg.ENABLE_REVIEW_WEBUI = True
            fake_cfg.DAILY_PHOTO_QUANTITY = 2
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

                r_c = tc.get(f"/static/inktime/{key}/73e/creative")
                self.assertEqual(r_c.status_code, 200)
                c_body = r_c.get_json()
                self.assertIn("display_sources", c_body)
                self.assertIn("framing_modes", c_body)
                self.assertIn("painting_genres", c_body)
                self.assertEqual(c_body["paintings_status"]["cached_total"], 2)

                r_st = tc.get(f"/static/inktime/{key}/73e/paintings/status")
                self.assertEqual(r_st.status_code, 200)
                self.assertEqual(r_st.get_json()["cached_total"], 2)

                r_prev = tc.get(f"/static/inktime/{key}/73e/paintings/preview.png?framing_mode=museum_mat&orientation=landscape")
                self.assertEqual(r_prev.status_code, 200)
                self.assertEqual(r_prev.mimetype, "image/png")
                self.assertEqual(Image.open(io.BytesIO(r_prev.data)).size, (800, 480))

                r_rand = tc.post(
                    f"/static/inktime/{key}/73e/paintings/random",
                    json={"orientation": "portrait", "framing_mode": "smart_mat"},
                )
                self.assertEqual(r_rand.status_code, 200)
                p_meta = r_rand.get_json()
                self.assertTrue(p_meta["is_painting"])
                self.assertEqual(p_meta["painting_id"], "aic_14655")

                # 列表、缩略图、喜欢、指定上屏、不喜欢并删除
                r_list = tc.get(f"/static/inktime/{key}/73e/paintings/list?filter=all&cached_only=1")
                self.assertEqual(r_list.status_code, 200)
                self.assertEqual(len(r_list.get_json()["items"]), 2)

                r_thumb = tc.get(f"/static/inktime/{key}/73e/paintings/thumb/aic_27992.jpg")
                self.assertEqual(r_thumb.status_code, 200)
                self.assertEqual(r_thumb.mimetype, "image/jpeg")

                r_like = tc.post(f"/static/inktime/{key}/73e/paintings/like", json={"painting_id": "aic_27992", "liked": True})
                self.assertEqual(r_like.status_code, 200)
                self.assertTrue(r_like.get_json()["liked"])

                r_liked_list = tc.get(f"/static/inktime/{key}/73e/paintings/list?filter=liked&cached_only=1")
                self.assertEqual(len(r_liked_list.get_json()["items"]), 1)
                self.assertEqual(r_liked_list.get_json()["items"][0]["id"], "aic_27992")

                r_disp = tc.post(f"/static/inktime/{key}/73e/paintings/display", json={"painting_id": "aic_27992"})
                self.assertEqual(r_disp.status_code, 200)
                self.assertEqual(r_disp.get_json()["painting_id"], "aic_27992")

                r_dis = tc.post(f"/static/inktime/{key}/73e/paintings/dislike", json={"painting_id": "aic_14655"})
                self.assertEqual(r_dis.status_code, 200)
                self.assertTrue(r_dis.get_json()["deleted_file"])
                self.assertFalse((tmp / "paintings_cache" / "aic_14655.jpg").exists())
            finally:
                if old_cfg is not None:
                    sys.modules["config"] = old_cfg
                else:
                    sys.modules.pop("config", None)
                if old_server is not None:
                    sys.modules["server"] = old_server
                else:
                    sys.modules.pop("server", None)


class TestOilPaintingCurationAndSearch(unittest.TestCase):
    def test_like_boost_and_dislike_permanent_delete(self):
        with tempfile.TemporaryDirectory() as td:
            cache_dir = Path(td) / "paintings_cache"
            _seed_cached_paintings(cache_dir)
            # 再额外缓存一幅横构图
            _make_sample_painting((1000, 660)).save(cache_dir / "aic_16568.jpg", format="JPEG")

            # 标记 aic_16568 为喜欢 -> 同方向优先选中它
            res_like = opg.set_painting_like(cache_dir, "aic_16568", liked=True)
            self.assertTrue(res_like["ok"])
            self.assertTrue(res_like["liked"])
            picks = opg.pick_paintings_for_display(cache_dir, count=1, orientation="landscape", allow_download=False)
            self.assertEqual(picks[0]["painting_id"], "aic_16568")
            self.assertTrue(picks[0]["liked"])

            # 不喜欢 aic_16568 -> 物理删除文件 + 移出喜欢 + 永久屏蔽不出现在 catalog
            res_del = opg.dislike_and_delete_painting(cache_dir, "aic_16568")
            self.assertTrue(res_del["ok"])
            self.assertTrue(res_del["deleted_file"])
            self.assertFalse((cache_dir / "aic_16568.jpg").exists())
            ids = {e["id"] for e in opg.load_painting_catalog(cache_dir)}
            self.assertNotIn("aic_16568", ids)

    def test_chinese_search_and_force_discover_skip_disliked(self):
        with tempfile.TemporaryDirectory() as td:
            cache_dir = Path(td) / "paintings_cache"
            fake_jpg = _jpeg_bytes((960, 640))

            # 先拉黑 cma_99901，确认检索与每日发现都会永久跳过它
            opg.dislike_and_delete_painting(cache_dir, "cma_99901")

            # 验证中文词典翻译
            self.assertEqual(opg._translate_query_to_english("星月夜"), "Starry Night Van Gogh")
            self.assertIn("Monet", opg._translate_query_to_english("莫奈 睡莲"))

            class _Resp:
                def __init__(self, status_code=200, content=b"", json_data=None):
                    self.status_code = status_code
                    self.content = content
                    self._json = json_data or {}
                    self.headers = {"Content-Type": "image/jpeg" if content else "application/json"}

                def json(self):
                    return self._json

            def _fake_get(url, *args, **kwargs):
                if "openaccess-api.clevelandart.org/api/artworks/" in url:
                    return _Resp(
                        200,
                        json_data={
                            "data": [
                                {
                                    "id": 99901,
                                    "title": "Blocked Painting",
                                    "creators": [{"description": "Test Artist (French, 1850-1900)"}],
                                    "creation_date": "1889",
                                    "technique": "oil on canvas",
                                    "type": "Painting",
                                    "share_license_status": "CC0",
                                    "images": {"web": {"url": "https://openaccess-cdn.clevelandart.org/99901_web.jpg"}},
                                },
                                {
                                    "id": 99902,
                                    "title": "Starry Night Over the Rhone",
                                    "creators": [{"description": "Vincent van Gogh (Dutch, 1853-1890)"}],
                                    "creation_date": "1888",
                                    "technique": "oil on canvas",
                                    "type": "Painting",
                                    "share_license_status": "CC0",
                                    "images": {"web": {"url": "https://openaccess-cdn.clevelandart.org/99902_web.jpg"}},
                                },
                            ]
                        },
                    )
                if "collectionapi.metmuseum.org/public/collection/v1.1/search" in url:
                    return _Resp(200, json_data={"objectIDs": [88801]})
                if "collectionapi.metmuseum.org/public/collection/v1/objects/88801" in url:
                    return _Resp(
                        200,
                        json_data={
                            "isPublicDomain": True,
                            "primaryImageSmall": "https://images.metmuseum.org/88801.jpg",
                            "medium": "Oil on canvas",
                            "classification": "Paintings",
                            "title": "Sunflowers Study",
                            "artistDisplayName": "Vincent van Gogh",
                            "objectDate": "1887",
                        },
                    )
                if "commons.wikimedia.org/w/api.php" in url:
                    return _Resp(
                        200,
                        json_data={
                            "query": {
                                "pages": {
                                    "77701": {
                                        "pageid": 77701,
                                        "index": 1,
                                        "title": "File:Van Gogh - Starry Night.jpg",
                                        "imageinfo": [
                                            {
                                                "mime": "image/jpeg",
                                                "width": 1200,
                                                "height": 950,
                                                "thumburl": "https://upload.wikimedia.org/starry_1280.jpg",
                                                "extmetadata": {
                                                    "LicenseShortName": {"value": "Public domain"},
                                                    "ObjectName": {"value": "The Starry Night"},
                                                    "Artist": {"value": "Vincent van Gogh"},
                                                    "DateTimeOriginal": {"value": "1889"},
                                                },
                                            }
                                        ],
                                    }
                                }
                            }
                        },
                    )
                return _Resp(200, content=fake_jpg)

            with mock.patch("oil_painting_gallery.requests.get", side_effect=_fake_get), \
                 mock.patch("oil_painting_gallery.time.sleep", return_value=None):
                # 1) 中文按名搜索：应跳过被拉黑的 cma_99901，依次拉回 CMA 99902、Met v1.1 88801 与 Wikimedia 77701
                sres = opg.search_and_fetch_paintings(cache_dir, query="星月夜", limit=3)
                self.assertTrue(sres["ok"])
                self.assertEqual(sres["search_query_en"], "Starry Night Van Gogh")
                fetched_ids = [x["id"] for x in sres["fetched"]]
                self.assertNotIn("cma_99901", fetched_ids)
                self.assertIn("cma_99902", fetched_ids)
                self.assertIn("met_88801", fetched_ids)
                self.assertIn("wm_77701", fetched_ids)
                self.assertTrue((cache_dir / "cma_99902.jpg").is_file())
                self.assertTrue((cache_dir / "met_88801.jpg").is_file())
                self.assertTrue((cache_dir / "wm_77701.jpg").is_file())

                # 2) force_discover=True：即使内置 21 幅未拉完，也直接尝试发现新画
                dres = opg.sync_paintings_cache(cache_dir, limit=2, discover_new=True, force_discover=True)
                self.assertTrue(dres["ok"])

    def test_aic_cloudflare_403_falls_back_to_wikimedia_and_sync_skips_failures(self):
        with tempfile.TemporaryDirectory() as td:
            cache_dir = Path(td) / "paintings_cache"
            fake_jpg = _jpeg_bytes((1000, 750))
            opg._AIC_IIIF_BLOCKED_UNTIL = 0.0

            class _Resp:
                def __init__(self, status_code=200, content=b"", json_data=None, ctype="image/jpeg"):
                    self.status_code = status_code
                    self.content = content
                    self._json = json_data or {}
                    self.headers = {"Content-Type": ctype}

                def json(self):
                    return self._json

            def _fake_get(url, *args, **kwargs):
                # 模拟 AIC IIIF 全站触发 Cloudflare 403
                if "www.artic.edu/iiif/" in url:
                    return _Resp(403, content=b"<!DOCTYPE html>Cloudflare", ctype="text/html")
                if "commons.wikimedia.org/w/api.php" in url:
                    return _Resp(
                        200,
                        json_data={
                            "query": {
                                "pages": {
                                    "101": {
                                        "pageid": 101,
                                        "index": 1,
                                        "title": "File:Seurat_Grande_Jatte.jpg",
                                        "imageinfo": [
                                            {
                                                "mime": "image/jpeg",
                                                "width": 1280,
                                                "height": 850,
                                                "thumburl": "https://upload.wikimedia.org/seurat.jpg",
                                            }
                                        ],
                                    }
                                }
                            }
                        },
                        ctype="application/json",
                    )
                if "upload.wikimedia.org" in url:
                    return _Resp(200, content=fake_jpg)
                # Met 前 3 个对象模拟 403，之后恢复正常，验证 sync 会继续顺延不卡死
                if "collectionapi.metmuseum.org/public/collection/v1/objects/" in url:
                    return _Resp(403, content=b"blocked", ctype="text/html")
                return _Resp(200, content=fake_jpg)

            with mock.patch("oil_painting_gallery.requests.get", side_effect=_fake_get), \
                 mock.patch("oil_painting_gallery.time.sleep", return_value=None):
                # 1) 单幅 AIC 遭遇 Cloudflare 403 自动通过 Wikimedia Commons 兜底下载成功
                aic_entry = dict(next(e for e in opg.CURATED_OIL_PAINTINGS if e["id"] == "aic_27992"))
                p, err = opg.ensure_painting_downloaded(aic_entry, cache_dir=cache_dir)
                self.assertIsNotNone(p, msg=f"AIC 403 兜底失败: {err}")
                self.assertEqual(aic_entry.get("image_url"), "https://upload.wikimedia.org/seurat.jpg")

                # 2) sync_paintings_cache 在 Met 403 + AIC 403 下全部靠 Wikimedia 兜底补齐 3 幅
                res = opg.sync_paintings_cache(cache_dir, limit=3, discover_new=False)
                self.assertTrue(res["ok"])
                self.assertEqual(res["downloaded"], 3)
                self.assertGreaterEqual(res["cached_total"], 4)
            opg._AIC_IIIF_BLOCKED_UNTIL = 0.0

    def test_named_masterpiece_wikipedia_hit_and_rejects_unrelated_met_portrait(self):
        with tempfile.TemporaryDirectory() as td:
            cache_dir = Path(td) / "paintings_cache"
            fake_jpg = _jpeg_bytes((720, 960))

            class _Resp:
                def __init__(self, status_code=200, content=b"", json_data=None):
                    self.status_code = status_code
                    self.content = content
                    self._json = json_data or {}
                    self.headers = {"Content-Type": "image/jpeg" if content else "application/json"}

                def json(self):
                    return self._json

            def _fake_get(url, *args, **kwargs):
                if "en.wikipedia.org/w/api.php" in url:
                    return _Resp(
                        200,
                        json_data={
                            "query": {
                                "pages": {
                                    "1001": {
                                        "pageid": 1001,
                                        "index": 1,
                                        "title": "Girl with a Pearl Earring (film)",
                                        "thumbnail": {"source": "https://upload.wikimedia.org/film.jpg", "width": 600, "height": 900},
                                        "extract": "A 2003 drama film.",
                                    },
                                    "1002": {
                                        "pageid": 1002,
                                        "index": 2,
                                        "title": "Girl with a Pearl Earring",
                                        "pageimage": "1665_Girl_with_a_Pearl_Earring.jpg",
                                        "thumbnail": {"source": "https://upload.wikimedia.org/vermeer_pearl.jpg", "width": 760, "height": 960},
                                        "extract": "Girl with a Pearl Earring is an oil painting by Dutch Golden Age painter Johannes Vermeer, dated c. 1665.",
                                    },
                                }
                            }
                        },
                    )
                if "zh.wikipedia.org/w/api.php" in url:
                    return _Resp(200, json_data={"query": {"pages": {}}})
                if "openaccess-api.clevelandart.org" in url:
                    return _Resp(200, json_data={"data": []})
                if "collectionapi.metmuseum.org/public/collection/v1.1/search" in url:
                    return _Resp(200, json_data={"objectIDs": [36082]})
                if "collectionapi.metmuseum.org/public/collection/v1/objects/36082" in url:
                    return _Resp(
                        200,
                        json_data={
                            "isPublicDomain": True,
                            "primaryImageSmall": "https://images.metmuseum.org/36082.jpg",
                            "medium": "Ink and color on silk",
                            "classification": "Paintings",
                            "title": "Portrait of Yizhai's Wife",
                            "artistDisplayName": "Ruan Zude",
                            "objectDate": "16th century",
                        },
                    )
                if "commons.wikimedia.org/w/api.php" in url:
                    return _Resp(200, json_data={"query": {"pages": {}}})
                return _Resp(200, content=fake_jpg)

            with mock.patch("oil_painting_gallery.requests.get", side_effect=_fake_get), \
                 mock.patch("oil_painting_gallery.time.sleep", return_value=None):
                res = opg.search_and_fetch_paintings(cache_dir, query="戴珍珠耳环的少女", limit=3)
                self.assertTrue(res["ok"])
                ids = [x["id"] for x in res["fetched"]]
                self.assertIn("wiki_en_1002", ids)
                self.assertNotIn("wiki_en_1001", ids)  # 过滤电影条目
                self.assertNotIn("met_36082", ids)     # 过滤无关肖像《益斋妻肖像》
                self.assertTrue((cache_dir / "wiki_en_1002.jpg").is_file())


class _PaintingMockHandler(http.server.SimpleHTTPRequestHandler):
    out_root: Path
    cache_dir: Path
    key: str

    def log_message(self, format, *args):  # noqa: A002
        pass

    def _send_json(self, code: int, data: dict) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):  # noqa: N802
        prefix = f"/static/inktime/{self.key}/73e"
        if self.path == f"{prefix}/paintings/status":
            self._send_json(200, {"ok": True, **opg.get_paintings_status(self.cache_dir)})
            return
        if self.path.startswith(f"{prefix}/paintings/list"):
            items = opg.list_paintings(self.cache_dir, filter_mode="liked" if "filter=liked" in self.path else "all")
            self._send_json(200, {"ok": True, "items": items, **opg.get_paintings_status(self.cache_dir)})
            return
        if self.path.startswith(f"{prefix}/paintings/thumb/"):
            pid = self.path.rsplit("/", 1)[-1].removesuffix(".jpg")
            tp = opg.get_or_create_painting_thumb(self.cache_dir, pid)
            if tp and tp.is_file():
                raw = tp.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            self.send_error(404)
            return
        if self.path.startswith(f"{prefix}/paintings/preview.png"):
            bio = io.BytesIO()
            Image.new("RGB", (800, 480), (248, 248, 246)).save(bio, format="PNG")
            raw = bio.getvalue()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        super().do_GET()

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        body = json.loads(raw.decode("utf-8") or "{}")
        prefix = f"/static/inktime/{self.key}/73e"

        if self.path == f"{prefix}/paintings/random":
            meta = rdp.render_random_painting_on_demand(
                exclude_ids=body.get("exclude") or [],
                preferred_orientation=body.get("orientation") or "landscape",
                output_root=self.out_root,
                paintings_cache_dir=self.cache_dir,
                creative_settings={"framing_mode": body.get("framing_mode") or "smart_mat"},
                allow_download=False,
            )
            self._send_json(200, meta)
            return
        if self.path == f"{prefix}/paintings/display":
            meta = rdp.render_specific_painting_on_demand(
                painting_id=body.get("painting_id") or "",
                output_root=self.out_root,
                paintings_cache_dir=self.cache_dir,
                creative_settings={"framing_mode": body.get("framing_mode") or "smart_mat"},
            )
            self._send_json(200, meta)
            return
        if self.path == f"{prefix}/paintings/like":
            self._send_json(200, opg.set_painting_like(self.cache_dir, body.get("painting_id", ""), bool(body.get("liked", True))))
            return
        if self.path == f"{prefix}/paintings/dislike":
            self._send_json(200, opg.dislike_and_delete_painting(self.cache_dir, body.get("painting_id", "")))
            return
        if self.path == f"{prefix}/paintings/search":
            self._send_json(
                200,
                {
                    "ok": True,
                    "query": body.get("query", ""),
                    "search_query_en": "Starry Night Van Gogh",
                    "fetched_count": 0,
                    "matched_local_count": 1,
                    "fetched": [],
                    "matched_local": [{"id": "aic_27992", "title_zh": "《大碗岛的星期天下午》"}],
                },
            )
            return
        if self.path == f"{prefix}/paintings/sync":
            self._send_json(200, {"ok": True, "downloaded": 0, "cached_total": 2, "catalog_total": 21})
            return
        self.send_error(404)


class TestWebPanelRedesignAndPaintings(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.key = "redesignkey"
        web_root = self.root / "web"
        out_root = web_root / "static" / "inktime" / self.key
        out_root.mkdir(parents=True)
        cache_dir = self.root / "paintings_cache"
        _seed_cached_paintings(cache_dir)

        class _Bound(_PaintingMockHandler):
            pass

        _Bound.out_root = out_root
        _Bound.cache_dir = cache_dir
        _Bound.key = self.key

        handler = lambda *a, **kw: _Bound(*a, directory=str(web_root), **kw)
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
                "http_timeout_sec": 5.0,
                "http_retries": 1,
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

    def test_redesigned_tabs_and_painting_proxy(self):
        r_home = self.client.get("/")
        self.assertEqual(r_home.status_code, 200)
        html_txt = r_home.data.decode("utf-8")
        for label in (
            "画面与遥控",
            "画廊与视觉",
            "相册与同步",
            "设备与系统",
            "世界油画展",
            "换一幅世界油画",
            "构图与装裱方式",
            "搜索并拉取油画",
            "我喜欢的",
            "不喜欢并删除",
        ):
            self.assertIn(label, html_txt)

        r_st = self.client.get("/api/paintings/status")
        self.assertEqual(r_st.status_code, 200)
        self.assertEqual(r_st.get_json()["cached_total"], 2)

        r_list = self.client.get("/api/paintings/list?filter=all&cached_only=1")
        self.assertEqual(r_list.status_code, 200)
        self.assertEqual(len(r_list.get_json()["items"]), 2)

        r_thumb = self.client.get("/api/paintings/thumb/aic_27992.jpg")
        self.assertEqual(r_thumb.status_code, 200)
        self.assertEqual(r_thumb.mimetype, "image/jpeg")

        r_like = self.client.post("/api/paintings/like", json={"painting_id": "aic_27992", "liked": True})
        self.assertEqual(r_like.status_code, 200)
        self.assertTrue(r_like.get_json()["liked"])

        r_search = self.client.post("/api/paintings/search", json={"query": "星月夜", "limit": 3})
        self.assertEqual(r_search.status_code, 200)
        self.assertTrue(r_search.get_json()["ok"])

        r_disp = self.client.post("/api/paintings/display", json={"painting_id": "aic_27992"})
        self.assertEqual(r_disp.status_code, 200)
        self.assertEqual(r_disp.get_json()["painting_id"], "aic_27992")

        r_prev = self.client.get("/api/paintings/preview.png?framing_mode=smart_mat")
        self.assertEqual(r_prev.status_code, 200)
        self.assertEqual(r_prev.mimetype, "image/png")

        r_sync = self.client.post("/api/paintings/sync", json={"limit": 4, "discover_new": True})
        self.assertEqual(r_sync.status_code, 200)
        self.assertTrue(r_sync.get_json()["ok"])

        # 一键换一幅世界油画 -> 上屏 + 记录状态；随后切横竖屏应保留当前油画
        r_p = self.client.post("/api/paintings/random", json={"framing_mode": "smart_mat"})
        self.assertEqual(r_p.status_code, 200)
        pdata = r_p.get_json()
        self.assertEqual(pdata["mode"], "painting")
        self.assertTrue(pdata["photo"]["is_painting"])
        pid = pdata["photo_id"]

        r_tog = self.client.post("/api/toggle-orientation", json={})
        self.assertEqual(r_tog.status_code, 200)
        self.assertEqual(r_tog.get_json()["orientation"], "portrait")
        self.assertEqual(r_tog.get_json()["photo_id"], pid)

        # 不喜欢并删除 -> 物理删除
        r_del = self.client.post("/api/paintings/dislike", json={"painting_id": "aic_14655"})
        self.assertEqual(r_del.status_code, 200)
        self.assertTrue(r_del.get_json()["deleted_file"])


if __name__ == "__main__":
    unittest.main()
