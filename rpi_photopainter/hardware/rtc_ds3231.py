#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Waveshare RPi Zero PhotoPainter 板载高精度 RTC（DS3231，I2C 地址 0x68）工具：
- 优先通过内核 RTC 驱动（dtoverlay=i2c-rtc,ds3231 -> /dev/rtc0 + hwclock）读取与同步时间
- 若内核驱动尚未加载，自动回退通过 I2C 直读 DS3231 时间与板载温度寄存器
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from ..config_store import DEFAULT_CONFIG_PATH, load_client_config

logger = logging.getLogger("inktime.rtc")


def _bcd_to_int(b: int) -> int:
    return ((b >> 4) * 10) + (b & 0x0F)


def _open_i2c_bus(bus_num: int):
    try:
        from smbus2 import SMBus  # type: ignore
        return SMBus(bus_num)
    except ImportError:
        import smbus  # type: ignore
        return smbus.SMBus(bus_num)


def read_ds3231_i2c(i2c_bus: int = 1, addr: int = 0x68, bus=None) -> Dict[str, Any]:
    """通过 I2C 直读 DS3231 时间与芯片温度（未挂载内核 dtoverlay 时可用）。"""
    owns = bus is None
    b = bus if bus is not None else _open_i2c_bus(i2c_bus)
    try:
        regs = b.read_i2c_block_data(addr, 0x00, 7)
        sec = _bcd_to_int(regs[0] & 0x7F)
        minute = _bcd_to_int(regs[1] & 0x7F)
        hour_reg = regs[2]
        if hour_reg & 0x40:  # 12-hour mode
            hour = _bcd_to_int(hour_reg & 0x1F)
            if (hour_reg & 0x20) and hour < 12:
                hour += 12
            elif not (hour_reg & 0x20) and hour == 12:
                hour = 0
        else:
            hour = _bcd_to_int(hour_reg & 0x3F)
        day = _bcd_to_int(regs[4] & 0x3F)
        month = _bcd_to_int(regs[5] & 0x1F)
        year = 2000 + _bcd_to_int(regs[6])

        temp_regs = b.read_i2c_block_data(addr, 0x11, 2)
        t_msb = temp_regs[0] - 256 if temp_regs[0] > 127 else temp_regs[0]
        temp_c = round(t_msb + ((temp_regs[1] >> 6) * 0.25), 2)

        rtc_dt = dt.datetime(year, month, day, hour, minute, sec)
        return {
            "available": True,
            "mode": "i2c_direct",
            "rtc_time": rtc_dt.isoformat(timespec="seconds"),
            "temperature_c": temp_c,
            "system_time": dt.datetime.now().isoformat(timespec="seconds"),
            "error": "",
        }
    finally:
        if owns:
            try:
                b.close()
            except Exception:
                pass


def _read_sysfs_rtc(sysfs_dir: Path = Path("/sys/class/rtc/rtc0")) -> Optional[Dict[str, Any]]:
    """免 root 读取 Linux 内核暴露的 /sys/class/rtc/rtc0（当 dtoverlay 接管 0x68 时最可靠）。"""
    epoch_file = sysfs_dir / "since_epoch"
    date_file = sysfs_dir / "date"
    time_file = sysfs_dir / "time"
    if not sysfs_dir.exists():
        return None
    try:
        if epoch_file.exists():
            epoch = int(epoch_file.read_text(encoding="utf-8").strip())
            local_dt = dt.datetime.fromtimestamp(epoch).astimezone()
            return {
                "available": True,
                "mode": "kernel_sysfs",
                "rtc_time": local_dt.isoformat(timespec="seconds"),
                "system_time": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                "error": "",
            }
        if date_file.exists() and time_file.exists():
            d_txt = date_file.read_text(encoding="utf-8").strip()
            t_txt = time_file.read_text(encoding="utf-8").strip()
            if d_txt and t_txt:
                return {
                    "available": True,
                    "mode": "kernel_sysfs",
                    "rtc_time": f"{d_txt}T{t_txt}Z",
                    "system_time": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                    "error": "",
                }
    except Exception as exc:
        logger.debug("读取 %s 失败: %s", sysfs_dir, exc)
    return None


def read_rtc_status(
    i2c_bus: int = 1,
    addr: int = 0x68,
    enabled: bool = True,
    sysfs_dir: Path = Path("/sys/class/rtc/rtc0"),
) -> Dict[str, Any]:
    now_str = dt.datetime.now().isoformat(timespec="seconds")
    if not enabled:
        return {
            "available": False,
            "mode": "disabled",
            "rtc_time": "",
            "system_time": now_str,
            "error": "RTC 已在配置中禁用",
        }

    # 1) 优先免 root 读取内核 sysfs (/sys/class/rtc/rtc0)
    sysfs_res = _read_sysfs_rtc(sysfs_dir)
    if sysfs_res is not None:
        return sysfs_res

    # 2) 其次尝试 hwclock -r（需要相应权限）
    if Path("/dev/rtc0").exists():
        try:
            proc = subprocess.run(
                ["hwclock", "-r"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return {
                    "available": True,
                    "mode": "kernel_hwclock",
                    "rtc_time": proc.stdout.strip(),
                    "system_time": now_str,
                    "error": "",
                }
        except Exception as exc:
            logger.debug("hwclock 读取失败，尝试 I2C 回退: %s", exc)

    # 3) 回退通过 I2C 直读 DS3231（仅当内核未占用 0x68 时可用）
    try:
        return read_ds3231_i2c(i2c_bus=i2c_bus, addr=addr)
    except Exception as exc:
        return {
            "available": False,
            "mode": "unavailable",
            "rtc_time": "",
            "system_time": now_str,
            "error": str(exc),
        }


def sync_system_to_rtc() -> Dict[str, Any]:
    """联网校时后，将系统时间写入 DS3231 硬件时钟（sudo -n hwclock -w）。"""
    proc = subprocess.run(["sudo", "-n", "hwclock", "-w"], capture_output=True, text=True, timeout=10, check=False)
    return {
        "ok": proc.returncode == 0,
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
    }


def sync_rtc_to_system() -> Dict[str, Any]:
    """离线启动时，从 DS3231 硬件时钟恢复系统时间（sudo -n hwclock -s）。"""
    proc = subprocess.run(["sudo", "-n", "hwclock", "-s"], capture_output=True, text=True, timeout=10, check=False)
    return {
        "ok": proc.returncode == 0,
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Waveshare RPi Zero PhotoPainter DS3231 RTC 工具")
    parser.add_argument("-c", "--config", default=str(DEFAULT_CONFIG_PATH))
    parser.add_argument("action", choices=("status", "sync-to-rtc", "sync-from-rtc"), nargs="?", default="status")
    args = parser.parse_args(argv)

    cfg = load_client_config(Path(args.config))
    rtc_cfg = cfg.get("rtc", {})

    if args.action == "sync-to-rtc":
        res = sync_system_to_rtc()
    elif args.action == "sync-from-rtc":
        res = sync_rtc_to_system()
    else:
        res = read_rtc_status(
            i2c_bus=int(rtc_cfg.get("i2c_bus", 1)),
            addr=int(rtc_cfg.get("i2c_addr", 0x68)),
            enabled=bool(rtc_cfg.get("enabled", True)),
        )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
