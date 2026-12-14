#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
树莓派轻量系统健康诊断（纯标准库、免 root）：
- WiFi 信号强度（dBm）与当前 SSID
- 本机 IP / 主机名 / CPU 温度 / 连续运行时长
- 欠压检测（vcgencmd get_throttled，发现供电不足或劣质 USB 线）
"""

from __future__ import annotations

import socket
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except Exception:
        return ""


def _read_cpu_temp_c(thermal_path: Path = Path("/sys/class/thermal/thermal_zone0/temp")) -> Optional[float]:
    raw = _read_text(thermal_path)
    if not raw:
        return None
    try:
        return round(int(raw) / 1000.0, 1)
    except Exception:
        return None


def _read_uptime(uptime_path: Path = Path("/proc/uptime")) -> tuple[Optional[float], str]:
    raw = _read_text(uptime_path)
    if not raw:
        return None, ""
    try:
        sec = float(raw.split()[0])
    except Exception:
        return None, ""
    total_min = int(sec // 60)
    days, rem = divmod(total_min, 1440)
    hours, mins = divmod(rem, 60)
    parts = []
    if days > 0:
        parts.append(f"{days}天")
    if hours > 0 or days > 0:
        parts.append(f"{hours}小时")
    parts.append(f"{mins}分")
    return round(sec, 1), " ".join(parts)


def _read_wifi_signal_dbm(wireless_path: Path = Path("/proc/net/wireless")) -> Optional[int]:
    """解析 /proc/net/wireless 中的信号强度（dBm），免 root。"""
    raw = _read_text(wireless_path)
    if not raw:
        return None
    for line in raw.splitlines()[2:]:
        if ":" not in line:
            continue
        _, rest = line.split(":", 1)
        cols = rest.split()
        if len(cols) >= 3:
            try:
                val = float(cols[2].rstrip("."))
                # Linux 驱动常见直接返回负 dBm（如 -58.），若为正数则多为 0..100 质量值
                if val < 0:
                    return int(round(val))
                if val > 0:
                    return int(round(val - 256)) if val > 100 else int(round(val))
            except Exception:
                continue
    return None


def _read_wifi_ssid() -> str:
    try:
        proc = subprocess.run(
            ["iwgetid", "-r"],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except Exception:
        pass
    return ""


def _read_local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.0.2.1", 80))
            return str(s.getsockname()[0])
        finally:
            s.close()
    except Exception:
        return ""


def _read_throttled_flags() -> Dict[str, Any]:
    """读取树莓派固件欠压/降频标志（非树莓派环境自动返回空）。"""
    try:
        proc = subprocess.run(
            ["vcgencmd", "get_throttled"],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        if proc.returncode == 0 and "=" in proc.stdout:
            hex_str = proc.stdout.strip().split("=", 1)[1]
            flags = int(hex_str, 16)
            return {
                "throttled_raw": hex_str,
                "under_voltage_now": bool(flags & 0x1),
                "under_voltage_occurred": bool(flags & 0x10000),
            }
    except Exception:
        pass
    return {
        "throttled_raw": "",
        "under_voltage_now": False,
        "under_voltage_occurred": False,
    }


def read_system_health() -> Dict[str, Any]:
    uptime_sec, uptime_human = _read_uptime()
    throttled = _read_throttled_flags()
    return {
        "hostname": socket.gethostname(),
        "ip_address": _read_local_ip(),
        "wifi_ssid": _read_wifi_ssid(),
        "wifi_signal_dbm": _read_wifi_signal_dbm(),
        "cpu_temp_c": _read_cpu_temp_c(),
        "uptime_sec": uptime_sec,
        "uptime_human": uptime_human,
        **throttled,
    }
