#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import tempfile
import unittest
from pathlib import Path

from PIL import Image

from rpi_photopainter.driver.epd7in3e import (
    EPD7in3E,
    EPD_4BPP_BYTES,
    MockEPD7in3E,
    create_epd,
    pil_to_4bpp,
    rotate_4bpp_180,
)
from rpi_photopainter.driver.epdconfig import PhotoPainterHardware


class _FakeHardware:
    RST_PIN = PhotoPainterHardware.RST_PIN
    DC_PIN = PhotoPainterHardware.DC_PIN
    CS_PIN = PhotoPainterHardware.CS_PIN
    BUSY_PIN = PhotoPainterHardware.BUSY_PIN
    PWR_PIN = PhotoPainterHardware.PWR_PIN

    def __init__(self, busy_always_low: bool = False) -> None:
        self.busy_always_low = busy_always_low
        self.inited = False
        self.exited = False
        self.commands: list[int] = []
        self.bulk_bytes = 0
        self.pin_writes: list[tuple[int, int]] = []

    def module_init(self) -> int:
        self.inited = True
        return 0

    def digital_write(self, pin: int, value: int) -> None:
        self.pin_writes.append((pin, value))

    def digital_read(self, pin: int) -> int:
        if pin == self.BUSY_PIN:
            return 0 if self.busy_always_low else 1
        return 0

    def delay_ms(self, delay_ms: float) -> None:
        pass

    def spi_writebyte(self, data) -> None:
        # 上一次写 DC=0 时记录命令字节
        dc_writes = [v for p, v in self.pin_writes if p == self.DC_PIN]
        if dc_writes and dc_writes[-1] == 0:
            self.commands.extend(data)

    def spi_writebyte2(self, data: bytes) -> None:
        self.bulk_bytes += len(data)

    def module_exit(self, cleanup: bool = True) -> None:
        self.exited = True


class TestEpdDriver(unittest.TestCase):
    def test_photopainter_pwr_pin_is_bcm27(self) -> None:
        self.assertEqual(PhotoPainterHardware.PWR_PIN, 27)
        self.assertEqual(PhotoPainterHardware.RST_PIN, 17)
        self.assertEqual(PhotoPainterHardware.DC_PIN, 25)
        self.assertEqual(PhotoPainterHardware.BUSY_PIN, 24)
        self.assertEqual(PhotoPainterHardware.CS_PIN, 8)

    def test_epd7in3e_protocol_with_fake_hardware(self) -> None:
        hw = _FakeHardware()
        payload = bytes([0x12]) * EPD_4BPP_BYTES  # White + Yellow

        with EPD7in3E(hw=hw) as epd:
            epd.display_4bpp(payload, rotate_180=True)

        self.assertTrue(hw.inited)
        self.assertTrue(hw.exited)
        self.assertEqual(hw.bulk_bytes, EPD_4BPP_BYTES)
        # 校验关键指令：初始化 0xAA / 分辨率 0x61 / 帧写入 0x10 / 刷新 0x12 / 深睡 0x07
        for cmd in (0xAA, 0x61, 0x10, 0x12, 0x07):
            self.assertIn(cmd, hw.commands)

    def test_epd7in3e_busy_timeout(self) -> None:
        hw = _FakeHardware(busy_always_low=True)
        epd = EPD7in3E(hw=hw, busy_timeout_sec=0.05)
        with self.assertRaises(TimeoutError):
            epd.init()

    def test_mock_epd_validation_and_png_output(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            img = Image.new("RGB", (800, 480), (232, 232, 232))
            raw = pil_to_4bpp(img, already_dithered=True)
            self.assertEqual(len(raw), EPD_4BPP_BYTES)

            with create_epd(simulate=True, mock_output_dir=out_dir) as epd:
                self.assertIsInstance(epd, MockEPD7in3E)
                epd.display_4bpp(raw, rotate_180=False)
                self.assertEqual(epd.display_count, 1)
                self.assertTrue(epd.last_png_path and epd.last_png_path.exists())

                # 非法 nibble 0x44 必须被拦截
                with self.assertRaises(ValueError):
                    epd.display_4bpp(bytes([0x44]) * EPD_4BPP_BYTES)

                epd.clear()
                self.assertEqual(epd.clear_count, 1)

            self.assertEqual(epd.sleep_count, 1)

    def test_rotate_4bpp_180_helper(self) -> None:
        buf = bytearray([0x11] * EPD_4BPP_BYTES)
        buf[0] = 0x35  # pixel(0,0)=Red(3), pixel(1,0)=Blue(5)
        rot = rotate_4bpp_180(bytes(buf))
        # 旋转 180° 后最后两像素应为 Blue(5), Red(3) -> 0x53
        self.assertEqual(rot[-1], 0x53)
        self.assertEqual(rotate_4bpp_180(rot), bytes(buf))

    def test_photopainter_hardware_closes_pin_factory_on_exit(self) -> None:
        import sys
        import types
        from unittest import mock

        closed_factories = []
        created_devices = []

        class _DummyFactory:
            def close(self) -> None:
                closed_factories.append(self)

        class _DummyPinDev:
            def __init__(self, pin, **kwargs) -> None:
                self.pin = pin
                self.kwargs = kwargs
                self.closed = False
                self.value = 1
                created_devices.append(self)

            def on(self) -> None:
                self.value = 1

            def off(self) -> None:
                self.value = 0

            def close(self) -> None:
                self.closed = True

        fake_gpiozero = types.ModuleType("gpiozero")
        fake_gpiozero.Device = types.SimpleNamespace(
            pin_factory=None,
            _default_pin_factory=staticmethod(lambda: _DummyFactory()),
        )
        fake_gpiozero.LED = _DummyPinDev
        fake_gpiozero.Button = _DummyPinDev

        spi_closed = []

        class _DummySpiDev:
            def open(self, bus, dev) -> None:
                pass

            def close(self) -> None:
                spi_closed.append(True)

        fake_spidev = types.ModuleType("spidev")
        fake_spidev.SpiDev = _DummySpiDev

        with mock.patch.dict(sys.modules, {"gpiozero": fake_gpiozero, "spidev": fake_spidev}):
            hw = PhotoPainterHardware()
            self.assertEqual(hw.module_init(), 0)
            self.assertEqual(len(created_devices), 4)
            # 每个设备都使用了本次独立创建的 pin_factory
            for dev in created_devices:
                self.assertIsInstance(dev.kwargs.get("pin_factory"), _DummyFactory)

            hw.module_exit(cleanup=True)
            self.assertEqual(len(closed_factories), 1)
            self.assertTrue(all(d.closed for d in created_devices))
            self.assertEqual(len(spi_closed), 1)

    def test_photopainter_hardware_cleans_up_on_partial_init_failure(self) -> None:
        import sys
        import types
        from unittest import mock

        closed_factories = []
        created_leds = []

        class _DummyFactory:
            def close(self) -> None:
                closed_factories.append(self)

        class _DummyLED:
            def __init__(self, pin, **kwargs) -> None:
                self.pin = pin
                self.closed = False
                created_leds.append(self)

            def on(self) -> None:
                pass

            def off(self) -> None:
                pass

            def close(self) -> None:
                self.closed = True

        def _failing_button(pin, **kwargs):
            raise RuntimeError("GPIO busy")

        fake_gpiozero = types.ModuleType("gpiozero")
        fake_gpiozero.Device = types.SimpleNamespace(
            pin_factory=None,
            _default_pin_factory=staticmethod(lambda: _DummyFactory()),
        )
        fake_gpiozero.LED = _DummyLED
        fake_gpiozero.Button = _failing_button

        fake_spidev = types.ModuleType("spidev")
        fake_spidev.SpiDev = object

        with mock.patch.dict(sys.modules, {"gpiozero": fake_gpiozero, "spidev": fake_spidev}):
            hw = PhotoPainterHardware()
            with self.assertRaisesRegex(RuntimeError, "GPIO busy"):
                hw.module_init()
            # 即使中途失败，前面已申请的 3 个 LED 与 pin_factory 也必须全部释放
            self.assertEqual(len(created_leds), 3)
            self.assertTrue(all(d.closed for d in created_leds))
            self.assertEqual(len(closed_factories), 1)


if __name__ == "__main__":
    unittest.main()
