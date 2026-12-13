#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
InkTime 服务端后台照片分析任务管理器：
- 单实例运行 analyze_photos.py（避免并发重复触发）
- 实时流式解析 stdout 进度（扫描总数、已入库数、本批进度、百分比、ETA、当前文件名与最新 AI 文案）
- 支持分析完成后自动调用 render_daily_photo_73e.py 重新渲染今日 7.3" E6 照片
- 支持随时安全取消正在运行的分析子进程
"""

from __future__ import annotations

import datetime as dt
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Sequence


_RE_SCANNED = re.compile(r"扫描完成，共发现\s+(\d+)\s+张图片")
_RE_ALREADY = re.compile(r"数据库中已有\s+(\d+)\s+张已分析照片")
_RE_BATCH_PREP = re.compile(
    r"本次准备处理\s+(\d+)\s+张图片（快照总数\s+(\d+)，已分析\s+(\d+)）"
)
_RE_ITEM_DONE = re.compile(r"^\[(\d+)/(\d+)\]\s+(?:完成|处理):\s+(.+)$")
_RE_ITEM_FAIL = re.compile(r"^\[(\d+)/(\d+)\]\s+.*(?:失败|跳过|ERROR)")
_RE_PROGRESS = re.compile(
    r"\[进度\].*?(\d+(?:\.\d+)?)%\s+(\d+)/(\d+).*?(?:预计剩余\s+(\S+))?"
)
_RE_CAPTION = re.compile(r"一句话文案[：:]\s*(.+)$")


def _now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def _count_db_rows(db_path: Path) -> int:
    if not db_path.exists():
        return 0
    try:
        conn = sqlite3.connect(db_path, timeout=2.0)
        try:
            row = conn.execute("SELECT COUNT(*) FROM photo_scores").fetchone()
            return int(row[0]) if row else 0
        finally:
            conn.close()
    except Exception:
        return 0


class AnalyzeTaskManager:
    """管理单个后台照片分析 + 可选自动渲染任务，线程安全。"""

    def __init__(
        self,
        root_dir: Path,
        db_path: Path,
        python_bin: Optional[str] = None,
        analyze_cmd_builder: Optional[Callable[[int], Sequence[str]]] = None,
        render_cmd_builder: Optional[Callable[[], Sequence[str]]] = None,
        max_log_lines: int = 60,
    ) -> None:
        self.root_dir = Path(root_dir)
        self.db_path = Path(db_path)
        self.python_bin = python_bin or sys.executable
        self._analyze_cmd_builder = analyze_cmd_builder or (
            lambda concurrency: [
                self.python_bin,
                "-u",
                str(self.root_dir / "analyze_photos.py"),
                "-j",
                str(concurrency),
            ]
        )
        self._render_cmd_builder = render_cmd_builder or (
            lambda: [
                self.python_bin,
                "-u",
                str(self.root_dir / "render_daily_photo_73e.py"),
            ]
        )

        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._cancel_requested = False
        self._logs: Deque[str] = deque(maxlen=max_log_lines)
        self._start_monotonic: Optional[float] = None
        self._state: Dict[str, Any] = {
            "status": "idle",  # idle | running | rendering | completed | failed | canceled
            "phase": "空闲",
            "concurrency": 2,
            "auto_render": True,
            "scanned_total": 0,
            "already_done": 0,
            "batch_total": 0,
            "batch_done": 0,
            "batch_failed": 0,
            "overall_done": 0,
            "overall_total": 0,
            "percent": 0.0,
            "eta": "",
            "current_file": "",
            "last_caption": "",
            "started_at": "",
            "finished_at": "",
            "return_code": None,
            "rendered_after": False,
            "error": "",
        }

    def is_running(self) -> bool:
        with self._lock:
            return self._state["status"] in ("running", "rendering")

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            snap = dict(self._state)
            snap["logs"] = list(self._logs)
            if self._start_monotonic is not None and snap["status"] in ("running", "rendering"):
                snap["elapsed_sec"] = round(time.monotonic() - self._start_monotonic, 1)
            else:
                snap["elapsed_sec"] = snap.get("elapsed_sec", 0.0)
        snap["db_analyzed_count"] = _count_db_rows(self.db_path)
        return snap

    def start(self, concurrency: int = 2, auto_render: bool = True) -> tuple[bool, Dict[str, Any]]:
        """启动后台分析任务；若已有任务在运行，返回 (False, current_status)。"""
        conc = max(1, min(8, int(concurrency or 2)))
        with self._lock:
            if self._state["status"] in ("running", "rendering"):
                snap = dict(self._state)
                snap["logs"] = list(self._logs)
                snap["db_analyzed_count"] = _count_db_rows(self.db_path)
                return False, snap

            self._cancel_requested = False
            self._logs.clear()
            self._start_monotonic = time.monotonic()
            self._state.update(
                {
                    "status": "running",
                    "phase": "正在扫描相册目录...",
                    "concurrency": conc,
                    "auto_render": bool(auto_render),
                    "scanned_total": 0,
                    "already_done": 0,
                    "batch_total": 0,
                    "batch_done": 0,
                    "batch_failed": 0,
                    "overall_done": 0,
                    "overall_total": 0,
                    "percent": 0.0,
                    "eta": "",
                    "current_file": "",
                    "last_caption": "",
                    "started_at": _now_iso(),
                    "finished_at": "",
                    "elapsed_sec": 0.0,
                    "return_code": None,
                    "rendered_after": False,
                    "error": "",
                }
            )
            t = threading.Thread(
                target=self._run_worker,
                args=(conc, bool(auto_render)),
                daemon=True,
                name="inktime-analyze-worker",
            )
            t.start()

        return True, self.get_status()

    def cancel(self) -> Dict[str, Any]:
        """请求取消当前运行中的子进程。"""
        proc_to_stop: Optional[subprocess.Popen[str]] = None
        with self._lock:
            if self._state["status"] not in ("running", "rendering"):
                snap = dict(self._state)
                snap["logs"] = list(self._logs)
                snap["db_analyzed_count"] = _count_db_rows(self.db_path)
                return snap
            self._cancel_requested = True
            self._state["phase"] = "正在停止任务..."
            proc_to_stop = self._proc

        if proc_to_stop is not None:
            try:
                proc_to_stop.terminate()
            except Exception:
                pass
        return self.get_status()

    def _parse_line_locked(self, line: str) -> None:
        text = line.strip()
        if not text:
            return
        self._logs.append(text)

        m_scan = _RE_SCANNED.search(text)
        if m_scan:
            self._state["scanned_total"] = int(m_scan.group(1))
            self._state["phase"] = f"已扫描 {self._state['scanned_total']} 张图片，正在比对数据库..."
            return

        m_already = _RE_ALREADY.search(text)
        if m_already:
            self._state["already_done"] = int(m_already.group(1))
            return

        if "所有图片都已经在 photo_scores 中有记录" in text:
            self._state["batch_total"] = 0
            self._state["batch_done"] = 0
            self._state["percent"] = 100.0
            self._state["phase"] = "所有照片均已分析入库，无需重复处理"
            return

        m_prep = _RE_BATCH_PREP.search(text)
        if m_prep:
            batch_total = int(m_prep.group(1))
            overall_total = int(m_prep.group(2))
            already_done = int(m_prep.group(3))
            self._state["batch_total"] = batch_total
            self._state["overall_total"] = overall_total
            self._state["already_done"] = already_done
            self._state["overall_done"] = already_done
            if overall_total > 0:
                self._state["percent"] = round((already_done / overall_total) * 100.0, 1)
            self._state["phase"] = f"正在 AI 分析新增照片（共 {batch_total} 张）..."
            return

        m_done = _RE_ITEM_DONE.search(text)
        if m_done:
            idx = int(m_done.group(1))
            total = int(m_done.group(2))
            path_part = m_done.group(3).strip()
            self._state["batch_total"] = max(self._state["batch_total"], total)
            if "完成:" in text:
                self._state["batch_done"] = max(self._state["batch_done"], idx)
            self._state["current_file"] = Path(path_part).name
            if self._state["batch_total"] > 0 and self._state["overall_total"] == 0:
                self._state["percent"] = round((self._state["batch_done"] / self._state["batch_total"]) * 100.0, 1)
            return

        if _RE_ITEM_FAIL.search(text) or text.startswith("[ERROR]"):
            self._state["batch_failed"] = int(self._state.get("batch_failed", 0)) + 1
            return

        m_prog = _RE_PROGRESS.search(text)
        if m_prog:
            self._state["percent"] = float(m_prog.group(1))
            self._state["overall_done"] = int(m_prog.group(2))
            self._state["overall_total"] = int(m_prog.group(3))
            if m_prog.group(4):
                self._state["eta"] = m_prog.group(4)
            return

        m_cap = _RE_CAPTION.search(text)
        if m_cap:
            cap = m_cap.group(1).strip()
            if cap and cap != "(无)":
                self._state["last_caption"] = cap

    def _run_subprocess(self, cmd: Sequence[str], parse_progress: bool) -> int:
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        proc = subprocess.Popen(
            list(cmd),
            cwd=str(self.root_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
        )
        with self._lock:
            self._proc = proc

        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                with self._lock:
                    if parse_progress:
                        self._parse_line_locked(line)
                    else:
                        txt = line.strip()
                        if txt:
                            self._logs.append(txt)
        finally:
            try:
                proc.stdout.close()
            except Exception:
                pass
            rc = proc.wait()
            with self._lock:
                self._proc = None
        return rc

    def _run_worker(self, concurrency: int, auto_render: bool) -> None:
        try:
            cmd = self._analyze_cmd_builder(concurrency)
            rc = self._run_subprocess(cmd, parse_progress=True)

            with self._lock:
                canceled = self._cancel_requested

            if canceled:
                self._finish("canceled", "任务已手动停止", return_code=rc)
                return

            if rc != 0:
                self._finish(
                    "failed",
                    f"照片分析进程异常退出 (exit={rc})",
                    return_code=rc,
                    error=self._last_error_hint(rc),
                )
                return

            # 可选：分析完成后自动重新渲染今日 7.3" E6 产物
            rendered = False
            if auto_render:
                with self._lock:
                    self._state["status"] = "rendering"
                    self._state["phase"] = "分析完成，正在重新渲染今日 7.3\" E6 照片..."
                render_rc = self._run_subprocess(self._render_cmd_builder(), parse_progress=False)
                with self._lock:
                    canceled = self._cancel_requested
                if canceled:
                    self._finish("canceled", "任务已在渲染阶段停止", return_code=render_rc)
                    return
                if render_rc != 0:
                    self._finish(
                        "failed",
                        f"分析已入库，但重新渲染失败 (exit={render_rc})",
                        return_code=render_rc,
                        error=self._last_error_hint(render_rc),
                    )
                    return
                rendered = True

            with self._lock:
                batch_done = self._state["batch_done"]
                batch_total = self._state["batch_total"]
                self._state["percent"] = 100.0
                self._state["eta"] = "00:00:00"
                self._state["rendered_after"] = rendered
                if batch_total == 0:
                    msg = "全部照片均已入库（无新增未分析照片）"
                else:
                    msg = f"分析完成：本次新入库 {batch_done}/{batch_total} 张"
                if rendered:
                    msg += "，并已刷新今日 6 色渲染"
            self._finish("completed", msg, return_code=0)
        except Exception as exc:
            self._finish("failed", f"执行异常: {exc}", return_code=-1, error=str(exc))

    def _last_error_hint(self, rc: int) -> str:
        with self._lock:
            for line in reversed(self._logs):
                if any(k in line for k in ("ERROR", "Error", "Exception", "失败", "找不到", "没有")):
                    return line
        return f"子进程退出码 {rc}"

    def _finish(
        self,
        status: str,
        phase: str,
        return_code: Optional[int],
        error: str = "",
    ) -> None:
        with self._lock:
            elapsed = (
                round(time.monotonic() - self._start_monotonic, 1)
                if self._start_monotonic is not None
                else 0.0
            )
            self._state.update(
                {
                    "status": status,
                    "phase": phase,
                    "finished_at": _now_iso(),
                    "elapsed_sec": elapsed,
                    "return_code": return_code,
                    "error": error,
                }
            )
