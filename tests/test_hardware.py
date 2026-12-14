#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import unittest

from rpi_photopainter.hardware.rtc_ds3231 import read_ds3231_i2c
from rpi_photopainter.hardware.ups_ina219 import INA219Sensor, UPSProtectionGuard, UPSReading


class _FakeI2CBus:
    def __init__(self, regs: dict[int, list[int]]) -> None:
        self.regs = regs
        self.writes: list[tuple[int, int, list[int]]] = []

    def read_i2c_block_data(self, addr: int, reg: int, length: int) -> list[int]:
        return list(self.regs[reg][:length])

    def write_i2c_block_data(self, addr: int, reg: int, data: list[int]) -> None:
        self.writes.append((addr, reg, list(data)))

    def close(self) -> None:
        pass


class TestHardwareModules(unittest.TestCase):
    def test_ina219_reading_discharge_and_charge(self) -> None:
        # 3.90V -> (3.90 / 0.004) << 3 = 975 << 3 = 7800 (0x1E78)
        bus_raw = 975 << 3
        # -250mA 放电: -250 / 0.1524 ≈ -1640 -> uint16 = 65536 - 1640 = 63896
        cur_raw = 65536 - 1640
        pwr_raw = 320  # ~0.975W
        shunt_raw = 65536 - 250  # -2.5mV

        fake_bus = _FakeI2CBus(
            {
                0x01: [(shunt_raw >> 8) & 0xFF, shunt_raw & 0xFF],
                0x02: [(bus_raw >> 8) & 0xFF, bus_raw & 0xFF],
                0x03: [(pwr_raw >> 8) & 0xFF, pwr_raw & 0xFF],
                0x04: [(cur_raw >> 8) & 0xFF, cur_raw & 0xFF],
            }
        )
        sensor = INA219Sensor(i2c_bus=1, addr=0x43, bus=fake_bus)
        reading = sensor.read()

        self.assertTrue(reading.available)
        self.assertAlmostEqual(reading.bus_voltage_v, 3.9, places=2)
        self.assertAlmostEqual(reading.percent, 75.0, places=1)
        self.assertLess(reading.current_ma, 0)
        self.assertFalse(reading.is_charging)

    def test_ups_protection_guard_requires_consecutive_lows_and_ignores_charging(self) -> None:
        shutdown_called = []
        guard = UPSProtectionGuard(
            low_battery_percent=10.0,
            low_voltage_v=3.30,
            consecutive_checks=3,
            auto_shutdown=True,
            shutdown_fn=lambda: shutdown_called.append(True),
        )

        low_discharging = UPSReading(available=True, bus_voltage_v=3.10, percent=8.3, current_ma=-180.0, is_charging=False)
        low_charging = UPSReading(available=True, bus_voltage_v=3.10, percent=8.3, current_ma=450.0, is_charging=True)

        # 2 次低电尚未触发
        self.assertFalse(guard.evaluate(low_discharging)["shutdown_triggered"])
        self.assertFalse(guard.evaluate(low_discharging)["shutdown_triggered"])
        self.assertEqual(guard.low_streak, 2)

        # 插上充电器立即清零计数
        self.assertFalse(guard.evaluate(low_charging)["shutdown_triggered"])
        self.assertEqual(guard.low_streak, 0)

        # 连续 3 次低电放电触发安全关机
        guard.evaluate(low_discharging)
        guard.evaluate(low_discharging)
        res3 = guard.evaluate(low_discharging)
        self.assertTrue(res3["shutdown_triggered"])
        self.assertEqual(len(shutdown_called), 1)

    def test_ds3231_i2c_bcd_and_temperature_decoding(self) -> None:
        # 2026-12-12 08:35:49, temp = 24.75C (msb=24=0x18, lsb=0xC0)
        fake_bus = _FakeI2CBus(
            {
                0x00: [0x49, 0x35, 0x08, 0x06, 0x12, 0x12, 0x26],
                0x11: [0x18, 0xC0],
            }
        )
        res = read_ds3231_i2c(i2c_bus=1, addr=0x68, bus=fake_bus)
        self.assertTrue(res["available"])
        self.assertEqual(res["rtc_time"], "2026-12-12T08:35:49")
        self.assertAlmostEqual(res["temperature_c"], 24.75, places=2)


import tempfile
from pathlib import Path
from rpi_photopainter.hardware.rtc_ds3231 import read_ds3231_i2c, read_rtc_status


class _SysfsTestMixin:
    pass


# Extend TestHardwareModules with sysfs RTC & external_full tests
def _test_sysfs_rtc(self: TestHardwareModules) -> None:
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        (d / "since_epoch").write_text("1797109000\n", encoding="utf-8")
        res = read_rtc_status(enabled=True, sysfs_dir=d)
        self.assertTrue(res["available"])
        self.assertEqual(res["mode"], "kernel_sysfs")
        self.assertTrue(res["rtc_time"])


def _test_external_full(self: TestHardwareModules) -> None:
    # 4.10V, +1mA 浮充 -> external_full
    bus_raw = 1025 << 3
    fake_bus = _FakeI2CBus(
        {
            0x01: [0x00, 0x01],
            0x02: [(bus_raw >> 8) & 0xFF, bus_raw & 0xFF],
            0x03: [0x00, 0x02],
            0x04: [0x00, 0x07],
        }
    )
    reading = INA219Sensor(i2c_bus=1, addr=0x43, bus=fake_bus).read()
    self.assertEqual(reading.power_state, "external_full")
    self.assertTrue(reading.is_charging)


TestHardwareModules.test_sysfs_rtc_without_root = _test_sysfs_rtc
TestHardwareModules.test_ina219_external_full_state = _test_external_full


def _test_sys_health_parsers(self: TestHardwareModules) -> None:
    from rpi_photopainter.hardware.sys_health import (
        _read_cpu_temp_c,
        _read_uptime,
        _read_wifi_signal_dbm,
        read_system_health,
    )

    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        (d / "temp").write_text("47321\n", encoding="utf-8")
        (d / "uptime").write_text("90065.42 12345.00\n", encoding="utf-8")
        (d / "wireless").write_text(
            "Inter-| sta-|   Quality        |   Discarded packets\n"
            " face | tus | link level noise |  nwid  crypt   frag\n"
            " wlan0: 0000   58.  -52.  -256        0      0      0\n",
            encoding="utf-8",
        )
        self.assertEqual(_read_cpu_temp_c(d / "temp"), 47.3)
        sec, human = _read_uptime(d / "uptime")
        self.assertGreater(sec, 90000)
        self.assertEqual(human, "1天 1小时 1分")
        self.assertEqual(_read_wifi_signal_dbm(d / "wireless"), -52)

    snap = read_system_health()
    self.assertIn("hostname", snap)
    self.assertIn("under_voltage_now", snap)


TestHardwareModules.test_sys_health_parsers = _test_sys_health_parsers


if __name__ == "__main__":
    unittest.main()
