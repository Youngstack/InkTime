#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Waveshare RPi Zero PhotoPainter 板载 UPS（INA219，I2C 总线 1，地址 0x43）监控与低电量安全关机守护：
- 校准参数与微雪官方 RPi_Zero_PhotoPainter/UPS/INA219.py 保持一致
- 同时兼容 smbus2 与 python3-smbus；在无 I2C 的开发机上优雅降级
- 支持连续多次低电量确认后再执行安全关机，避免 WiFi/SPI 瞬时拉流误触发
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
import logging
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from ..config_store import DEFAULT_CONFIG_PATH, load_client_config

logger = logging.getLogger("inktime.ups")

_REG_CONFIG = 0x00
_REG_SHUNTVOLTAGE = 0x01
_REG_BUSVOLTAGE = 0x02
_REG_POWER = 0x03
_REG_CURRENT = 0x04
_REG_CALIBRATION = 0x05


def _open_i2c_bus(bus_num: int):
    try:
        from smbus2 import SMBus  # type: ignore
        return SMBus(bus_num)
    except ImportError:
        import smbus  # type: ignore
        return smbus.SMBus(bus_num)


@dataclasses.dataclass
class UPSReading:
    available: bool
    bus_voltage_v: float = 0.0
    shunt_voltage_mv: float = 0.0
    current_ma: float = 0.0
    power_w: float = 0.0
    percent: float = 0.0
    is_charging: bool = False
    power_state: str = "unknown"
    timestamp: str = ""
    error: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)


class INA219Sensor:
    """Waveshare PhotoPainter INA219 驱动（默认 I2C bus=1, addr=0x43）。"""

    def __init__(self, i2c_bus: int = 1, addr: int = 0x43, bus=None) -> None:
        self.bus_num = i2c_bus
        self.addr = addr
        self._bus = bus if bus is not None else _open_i2c_bus(i2c_bus)
        self._owns_bus = bus is None

        # 与官方 RPi_Zero_PhotoPainter/UPS/INA219.py 保持一致的 16V 5A 校准参数
        self._cal_value = 26868
        self._current_lsb = 0.1524   # mA per bit
        self._power_lsb = 0.003048   # W per bit
        self._configure_16v_5a()

    def close(self) -> None:
        if self._owns_bus and self._bus is not None:
            try:
                self._bus.close()
            except Exception:
                pass
            self._bus = None

    def __enter__(self) -> "INA219Sensor":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def _read_u16(self, reg: int) -> int:
        data = self._bus.read_i2c_block_data(self.addr, reg, 2)
        return (data[0] << 8) | data[1]

    def _read_s16(self, reg: int) -> int:
        val = self._read_u16(reg)
        return val - 65536 if val > 32767 else val

    def _write_u16(self, reg: int, val: int) -> None:
        self._bus.write_i2c_block_data(self.addr, reg, [(val >> 8) & 0xFF, val & 0xFF])

    def _configure_16v_5a(self) -> None:
        self._write_u16(_REG_CALIBRATION, self._cal_value)
        # RANGE_16V(0) | DIV_2_80MV(1) | 12BIT_32S(0x0D) | 12BIT_32S(0x0D) | SANDBVOLT_CONTINUOUS(0x07)
        config = (0x00 << 13) | (0x01 << 11) | (0x0D << 7) | (0x0D << 3) | 0x07
        self._write_u16(_REG_CONFIG, config)

    def read(self) -> UPSReading:
        self._write_u16(_REG_CALIBRATION, self._cal_value)
        shunt_mv = self._read_s16(_REG_SHUNTVOLTAGE) * 0.01
        self._read_u16(_REG_BUSVOLTAGE)  # 触发一次读取刷新寄存器（沿用官方驱动）
        bus_v = (self._read_u16(_REG_BUSVOLTAGE) >> 3) * 0.004
        current_ma = self._read_s16(_REG_CURRENT) * self._current_lsb
        power_w = self._read_s16(_REG_POWER) * self._power_lsb

        percent = (bus_v - 3.0) / 1.2 * 100.0
        percent = max(0.0, min(100.0, percent))

        # 正电流 >20mA：充电中；-20~+20mA：外接供电/浮充已满；<-20mA：电池放电
        if current_ma > 20.0:
            power_state = "charging"
            is_charging = True
        elif current_ma >= -20.0:
            power_state = "external_full"
            is_charging = True
        else:
            power_state = "discharging"
            is_charging = False

        return UPSReading(
            available=True,
            bus_voltage_v=round(bus_v, 3),
            shunt_voltage_mv=round(shunt_mv, 3),
            current_ma=round(current_ma, 1),
            power_w=round(power_w, 3),
            percent=round(percent, 1),
            is_charging=is_charging,
            power_state=power_state,
            timestamp=dt.datetime.now().isoformat(timespec="seconds"),
        )


def read_ups_status(i2c_bus: int = 1, addr: int = 0x43, enabled: bool = True) -> UPSReading:
    if not enabled:
        return UPSReading(
            available=False,
            timestamp=dt.datetime.now().isoformat(timespec="seconds"),
            error="UPS 监控已在配置中禁用",
        )
    try:
        with INA219Sensor(i2c_bus=i2c_bus, addr=addr) as sensor:
            return sensor.read()
    except Exception as exc:
        return UPSReading(
            available=False,
            timestamp=dt.datetime.now().isoformat(timespec="seconds"),
            error=str(exc),
        )


class UPSProtectionGuard:
    """低电量连续确认与安全关机状态机。"""

    def __init__(
        self,
        low_battery_percent: float = 15.0,
        low_voltage_v: float = 3.45,
        consecutive_checks: int = 3,
        auto_shutdown: bool = True,
        shutdown_fn: Optional[Callable[[], None]] = None,
        pre_shutdown_fn: Optional[Callable[[], None]] = None,
    ) -> None:
        self.low_battery_percent = low_battery_percent
        self.low_voltage_v = low_voltage_v
        self.consecutive_checks = max(1, consecutive_checks)
        self.auto_shutdown = auto_shutdown
        self._shutdown_fn = shutdown_fn or self._default_shutdown
        self._pre_shutdown_fn = pre_shutdown_fn
        self.low_streak = 0

    @staticmethod
    def _default_shutdown() -> None:
        logger.critical("执行低电量安全关机: sudo -n /sbin/shutdown -h now")
        proc = subprocess.run(
            ["sudo", "-n", "/sbin/shutdown", "-h", "now"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            logger.error(
                "安全关机命令执行失败 (rc=%d, stderr=%s)！请重新运行 install_rpi.sh 配置免密关机权限。",
                proc.returncode,
                proc.stderr.strip(),
            )

    def evaluate(self, reading: UPSReading) -> Dict[str, Any]:
        if not reading.available:
            return {"low": False, "streak": self.low_streak, "shutdown_triggered": False}

        is_low = (not reading.is_charging) and (
            reading.percent <= self.low_battery_percent
            or reading.bus_voltage_v <= self.low_voltage_v
        )

        if is_low:
            self.low_streak += 1
            logger.warning(
                "检测到电池低电量 (%d/%d): %.2fV (%.1f%%), 电流 %.1fmA",
                self.low_streak,
                self.consecutive_checks,
                reading.bus_voltage_v,
                reading.percent,
                reading.current_ma,
            )
        else:
            if self.low_streak > 0:
                logger.info("电量/充电状态已恢复，重置低电量计数")
            self.low_streak = 0

        triggered = False
        if self.low_streak >= self.consecutive_checks:
            triggered = True
            if self.auto_shutdown:
                if self._pre_shutdown_fn is not None:
                    try:
                        self._pre_shutdown_fn()
                    except Exception as exc:
                        logger.warning("关机前日志上报失败（已忽略，继续关机）: %s", exc)
                self._shutdown_fn()
            else:
                logger.warning("已达低电量阈值但 auto_shutdown=false，仅告警不关机")

        return {
            "low": is_low,
            "streak": self.low_streak,
            "shutdown_triggered": triggered,
        }


def run_daemon(config_path: Path = DEFAULT_CONFIG_PATH) -> None:
    from .telemetry import upload_device_report

    cfg = load_client_config(config_path)
    ups_cfg = cfg.get("ups", {})
    if not ups_cfg.get("enabled", True):
        logger.info("UPS 守护未启用，退出")
        return

    telemetry_enabled = bool(cfg.get("telemetry_enabled", True))
    telemetry_interval = max(60.0, float(cfg.get("telemetry_interval_sec", 900)))

    def _send_pre_shutdown() -> None:
        if telemetry_enabled:
            logger.warning("低电量关机前尝试上报最后一次诊断日志至服务端...")
            upload_device_report(
                config_path=config_path,
                event="low_battery_shutdown",
                include_logs=True,
                timeout=5.0,
            )

    guard = UPSProtectionGuard(
        low_battery_percent=float(ups_cfg.get("low_battery_percent", 15.0)),
        low_voltage_v=float(ups_cfg.get("low_voltage_v", 3.45)),
        consecutive_checks=int(ups_cfg.get("consecutive_checks", 3)),
        auto_shutdown=bool(ups_cfg.get("auto_shutdown", True)),
        pre_shutdown_fn=_send_pre_shutdown,
    )
    poll_sec = max(5.0, float(ups_cfg.get("poll_interval_sec", 60)))
    i2c_bus = int(ups_cfg.get("i2c_bus", 1))
    i2c_addr = int(ups_cfg.get("i2c_addr", 0x43))

    logger.info(
        "启动 INA219 UPS 守护: bus=%d addr=0x%02X, 阈值<=%.1f%% 或 <=%.2fV (连续 %d 次), 周期 %.0fs, 遥测上报=%s(%.0fs)",
        i2c_bus,
        i2c_addr,
        guard.low_battery_percent,
        guard.low_voltage_v,
        guard.consecutive_checks,
        poll_sec,
        telemetry_enabled,
        telemetry_interval,
    )

    last_telemetry_monotonic = 0.0
    last_log_monotonic = 0.0
    last_power_state = ""
    steady_log_interval = 600.0  # 稳态外接供电每 10 分钟打一条摘要，避免刷屏冲掉刷屏服务日志

    while True:
        now_mono = time.monotonic()
        reading = read_ups_status(i2c_bus=i2c_bus, addr=i2c_addr, enabled=True)
        if reading.available:
            state_changed = reading.power_state != last_power_state
            should_log = (
                state_changed
                or reading.power_state == "discharging"
                or last_log_monotonic == 0.0
                or (now_mono - last_log_monotonic) >= steady_log_interval
            )
            if should_log:
                logger.info(
                    "UPS: %.2fV | %.1f%% | %.1fmA | %.2fW | %s",
                    reading.bus_voltage_v,
                    reading.percent,
                    reading.current_ma,
                    reading.power_w,
                    reading.power_state,
                )
                last_log_monotonic = now_mono
            last_power_state = reading.power_state

            res = guard.evaluate(reading)
            if res["shutdown_triggered"] and guard.auto_shutdown:
                break
        else:
            logger.warning("读取 INA219 失败: %s", reading.error)

        if telemetry_enabled and (last_telemetry_monotonic == 0.0 or (now_mono - last_telemetry_monotonic) >= telemetry_interval):
            rep = upload_device_report(config_path=config_path, event="heartbeat", include_logs=True, timeout=6.0)
            if rep.get("ok"):
                logger.info("已上报心跳与运行日志 (journal=%d, kernel=%d)", rep.get("journal_lines", 0), rep.get("kernel_lines", 0))
            last_telemetry_monotonic = now_mono

        time.sleep(poll_sec)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Waveshare RPi Zero PhotoPainter INA219 UPS 监控")
    parser.add_argument("-c", "--config", default=str(DEFAULT_CONFIG_PATH))
    parser.add_argument("--daemon", action="store_true", help="以后台守护模式持续监控并在低电量时安全关机")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    cfg_path = Path(args.config)
    if args.daemon:
        run_daemon(cfg_path)
        return 0

    cfg = load_client_config(cfg_path)
    ups_cfg = cfg.get("ups", {})
    reading = read_ups_status(
        i2c_bus=int(ups_cfg.get("i2c_bus", 1)),
        addr=int(ups_cfg.get("i2c_addr", 0x43)),
        enabled=bool(ups_cfg.get("enabled", True)),
    )
    print(json.dumps(reading.to_dict(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
