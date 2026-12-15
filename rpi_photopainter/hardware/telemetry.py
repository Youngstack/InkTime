#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Waveshare RPi Zero PhotoPainter 远程运行日志与健康遥测上报模块：
- 采集系统健康状态（WiFi 信号、IP、CPU 温度、运行时长、欠压标志）、INA219 UPS 与 DS3231 RTC 状态
- 采集近期 inktime-* systemd 日志与内核 WiFi/欠压日志，并自动脱敏 DOWNLOAD_KEY
- 上报至 Unraid 服务端 POST /static/inktime/<key>/73e/device/report，即使树莓派后续离线/低电关机，
  仍可在 Unraid /device 页面一目了然地回溯最后状态与关机前日志
"""

from __future__ import annotations

import datetime as dt
import logging
import socket
import subprocess
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import requests

from ..config_store import DEFAULT_CONFIG_PATH, load_client_config, load_state, resolve_relative
from .rtc_ds3231 import read_rtc_status
from .sys_health import read_system_health
from .ups_ina219 import read_ups_status

logger = logging.getLogger("inktime.telemetry")

DEFAULT_UNITS = (
    "inktime-refresh.service",
    "inktime-ups.service",
    "inktime-panel.service",
)


def _redact_lines(lines: Iterable[str], secrets: Iterable[str]) -> List[str]:
    clean_secrets = [s for s in secrets if s and len(s) >= 4]
    out: List[str] = []
    for line in lines:
        txt = line.rstrip("\r\n")
        for sec in clean_secrets:
            if sec in txt:
                txt = txt.replace(sec, "***")
        out.append(txt)
    return out


def collect_device_logs(
    max_journal_lines: int = 80,
    max_dmesg_lines: int = 25,
    redact_secrets: Iterable[str] = (),
) -> Dict[str, List[str]]:
    """尽力采集 inktime systemd 日志与内核 WiFi/欠压摘要（免 root，失败自动降级为空）。"""
    journal_lines: List[str] = []
    try:
        # 单独保留最近 20 条定时刷屏服务日志，防止被心跳或 Web 访问日志冲掉
        refresh_lines: List[str] = []
        proc_ref = subprocess.run(
            ["journalctl", "--no-pager", "-n", "20", "-u", "inktime-refresh.service"],
            capture_output=True,
            text=True,
            timeout=4.0,
            check=False,
        )
        if proc_ref.returncode == 0 and proc_ref.stdout.strip():
            refresh_lines = [
                ln for ln in proc_ref.stdout.splitlines() if ln.strip() and not ln.startswith("-- ")
            ]

        cmd = ["journalctl", "--no-pager", "-n", str(max(1, int(max_journal_lines)))]
        for unit in DEFAULT_UNITS:
            cmd.extend(["-u", unit])
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=4.0, check=False)
        general_lines: List[str] = []
        if proc.returncode == 0 and proc.stdout.strip():
            general_lines = proc.stdout.splitlines()[-max_journal_lines:]

        if refresh_lines:
            seen = set(general_lines)
            missing_refresh = [ln for ln in refresh_lines if ln not in seen]
            if missing_refresh:
                keep_general = max(20, int(max_journal_lines) - len(missing_refresh) - 1)
                journal_lines = (
                    ["--- [inktime-refresh.service 最近刷屏记录] ---"]
                    + missing_refresh
                    + ["--- [近期综合服务日志] ---"]
                    + general_lines[-keep_general:]
                )
            else:
                journal_lines = general_lines
        else:
            journal_lines = general_lines
    except Exception as exc:
        logger.debug("采集 journalctl 日志跳过: %s", exc)

    kernel_lines: List[str] = []
    try:
        proc = subprocess.run(
            ["dmesg", "--ctime"],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            keywords = ("brcmfmac", "wlan0", "under-voltage", "undervoltage", "throttl", "i2c", "rtc")
            matched = [
                ln for ln in proc.stdout.splitlines() if any(k in ln.lower() for k in keywords)
            ]
            kernel_lines = matched[-max_dmesg_lines:]
    except Exception as exc:
        logger.debug("采集 dmesg 摘要跳过: %s", exc)

    return {
        "journal": _redact_lines(journal_lines, redact_secrets),
        "kernel": _redact_lines(kernel_lines, redact_secrets),
    }


def build_device_report(
    config_path: Path = DEFAULT_CONFIG_PATH,
    event: str = "heartbeat",
    extra: Optional[Dict[str, Any]] = None,
    include_logs: bool = True,
) -> Dict[str, Any]:
    cfg = load_client_config(config_path)
    state_path = resolve_relative(config_path, str(cfg.get("state_path", "./state.json")))
    state = load_state(state_path)

    ups_cfg = cfg.get("ups", {})
    rtc_cfg = cfg.get("rtc", {})
    ups = read_ups_status(
        i2c_bus=int(ups_cfg.get("i2c_bus", 1)),
        addr=int(ups_cfg.get("i2c_addr", 0x43)),
        enabled=bool(ups_cfg.get("enabled", True)),
    ).to_dict()
    rtc = read_rtc_status(
        i2c_bus=int(rtc_cfg.get("i2c_bus", 1)),
        addr=int(rtc_cfg.get("i2c_addr", 0x68)),
        enabled=bool(rtc_cfg.get("enabled", True)),
    )
    sys_info = read_system_health()

    logs: Dict[str, List[str]] = {"journal": [], "kernel": []}
    if include_logs:
        logs = collect_device_logs(redact_secrets=[cfg.get("download_key", "")])

    safe_state = {
        "last_mode": state.get("last_mode", ""),
        "last_index": state.get("last_index"),
        "last_photo_id": state.get("last_photo_id", ""),
        "last_orientation": state.get("last_orientation", cfg.get("orientation", "")),
        "last_rotate_180": state.get("last_rotate_180", cfg.get("rotate_180", False)),
        "last_source": state.get("last_source", ""),
        "last_refresh_at": state.get("last_refresh_at", ""),
        "last_checked_at": state.get("last_checked_at", ""),
        "last_error": state.get("last_error", ""),
    }

    return {
        "reported_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "event": str(event or "heartbeat"),
        "hostname": sys_info.get("hostname") or socket.gethostname(),
        "orientation": cfg.get("orientation", "landscape"),
        "scheduled_mode": cfg.get("scheduled_mode", "daily"),
        "system": sys_info,
        "ups": ups,
        "rtc": rtc,
        "client_state": safe_state,
        "extra": extra or {},
        "logs": logs,
    }


def upload_device_report(
    config_path: Path = DEFAULT_CONFIG_PATH,
    event: str = "heartbeat",
    extra: Optional[Dict[str, Any]] = None,
    include_logs: bool = True,
    timeout: float = 8.0,
) -> Dict[str, Any]:
    """将设备诊断与日志上报到 InkTime 服务端；失败时不抛未捕获异常，返回 ok=False。"""
    try:
        cfg = load_client_config(config_path)
        server_url = str(cfg.get("server_url", "")).strip().rstrip("/")
        key = str(cfg.get("download_key", "")).strip()
        if not server_url or not key:
            return {"ok": False, "error": "未配置 server_url 或 download_key"}

        report = build_device_report(
            config_path=config_path,
            event=event,
            extra=extra,
            include_logs=include_logs,
        )
        url = f"{server_url}/static/inktime/{key}/73e/device/report"
        resp = requests.post(url, json=report, timeout=timeout)
        resp.raise_for_status()
        body = resp.json() if resp.content else {}
        return {
            "ok": True,
            "event": report["event"],
            "reported_at": report["reported_at"],
            "journal_lines": len(report["logs"].get("journal", [])),
            "kernel_lines": len(report["logs"].get("kernel", [])),
            "server": body,
        }
    except Exception as exc:
        logger.debug("上报设备诊断日志失败 (event=%s): %s", event, exc)
        return {"ok": False, "event": event, "error": str(exc)}
