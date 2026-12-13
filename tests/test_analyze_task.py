#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

from analyze_task_manager import AnalyzeTaskManager


class TestAnalyzeTaskManager(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "photos.db"
        conn = sqlite3.connect(self.db_path)
        conn.execute("CREATE TABLE photo_scores (path TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO photo_scores VALUES ('/photos/old_1.jpg')")
        conn.commit()
        conn.close()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_analyze_progress_parsing_and_auto_render(self) -> None:
        fake_analyze = self.root / "fake_analyze.py"
        fake_analyze.write_text(
            """
import time
print("[INFO] 扫描完成，共发现 3 张图片（文件总数 3）。", flush=True)
print("[INFO] 数据库中已有 1 张已分析照片（仅统计当前目录）。", flush=True)
print("[INFO] 本次准备处理 2 张图片（快照总数 3，已分析 1）。", flush=True)
time.sleep(0.05)
print("[1/2] 完成: /photos/trip/IMG_001.jpg", flush=True)
print("  一句话文案：春日里的风把花香吹得很远。", flush=True)
print("[进度] ██████████░░░░░ 66.7%  2/3  本张耗时  3.2s  预计剩余 00:00:03 ", flush=True)
time.sleep(0.05)
print("[2/2] 完成: /photos/trip/IMG_002.jpg", flush=True)
print("  一句话文案：傍晚海边留下一道金色水痕。", flush=True)
print("[进度] ███████████████ 100.0%  3/3  本张耗时  2.8s  预计剩余 00:00:00 ", flush=True)
print("[完成] 本批次处理完成。", flush=True)
""".strip(),
            encoding="utf-8",
        )
        render_marker = self.root / "rendered.flag"
        fake_render = self.root / "fake_render.py"
        fake_render.write_text(
            f"from pathlib import Path\nPath({str(render_marker)!r}).write_text('ok', encoding='utf-8')\nprint('[OK-73e] done', flush=True)\n",
            encoding="utf-8",
        )

        mgr = AnalyzeTaskManager(
            root_dir=self.root,
            db_path=self.db_path,
            analyze_cmd_builder=lambda c: [sys.executable, "-u", str(fake_analyze)],
            render_cmd_builder=lambda: [sys.executable, "-u", str(fake_render)],
        )

        idle = mgr.get_status()
        self.assertEqual(idle["status"], "idle")
        self.assertEqual(idle["db_analyzed_count"], 1)

        started, snap = mgr.start(concurrency=2, auto_render=True)
        self.assertTrue(started)
        self.assertEqual(snap["status"], "running")

        # 单实例保护：运行期间再次启动应返回 False
        started_again, _ = mgr.start(concurrency=2, auto_render=True)
        self.assertFalse(started_again)

        # 等待后台任务完成
        deadline = time.time() + 5.0
        while time.time() < deadline:
            cur = mgr.get_status()
            if cur["status"] in ("completed", "failed", "canceled"):
                break
            time.sleep(0.05)

        final = mgr.get_status()
        self.assertEqual(final["status"], "completed")
        self.assertTrue(final["rendered_after"])
        self.assertTrue(render_marker.exists())
        self.assertEqual(final["scanned_total"], 3)
        self.assertEqual(final["batch_total"], 2)
        self.assertEqual(final["batch_done"], 2)
        self.assertEqual(final["overall_done"], 3)
        self.assertEqual(final["overall_total"], 3)
        self.assertEqual(final["percent"], 100.0)
        self.assertEqual(final["current_file"], "IMG_002.jpg")
        self.assertEqual(final["last_caption"], "傍晚海边留下一道金色水痕。")

    def test_analyze_cancel(self) -> None:
        slow_script = self.root / "slow_analyze.py"
        slow_script.write_text(
            """
import time
print("[INFO] 扫描完成，共发现 10 张图片（文件总数 10）。", flush=True)
print("[INFO] 本次准备处理 10 张图片（快照总数 10，已分析 0）。", flush=True)
for i in range(50):
    time.sleep(0.1)
""".strip(),
            encoding="utf-8",
        )
        mgr = AnalyzeTaskManager(
            root_dir=self.root,
            db_path=self.db_path,
            analyze_cmd_builder=lambda c: [sys.executable, "-u", str(slow_script)],
            render_cmd_builder=lambda: [sys.executable, "-c", "print('noop')"],
        )

        started, _ = mgr.start(concurrency=2, auto_render=False)
        self.assertTrue(started)
        time.sleep(0.15)
        mgr.cancel()

        deadline = time.time() + 5.0
        while time.time() < deadline:
            cur = mgr.get_status()
            if cur["status"] in ("completed", "failed", "canceled"):
                break
            time.sleep(0.05)

        final = mgr.get_status()
        self.assertEqual(final["status"], "canceled")


if __name__ == "__main__":
    unittest.main()
