# -*- coding: utf-8 -*-
"""
Waveshare RPi Zero PhotoPainter 底层 SPI / GPIO 接口封装。

关键硬件说明（源自 Waveshare RPi Zero PhotoPainter 官方文档与源码）：
- 电源控制引脚 PWR_PIN 为 BCM GPIO 27（物理引脚 13），不同于通用 HAT 的 BCM 18！
- SPI0 CE0 由内核 spidev0.0 自动片选控制。
- 本模块采用惰性初始化，仅在调用 module_init() 时才占用 GPIO/SPI，确保在非树莓派环境可安全导入与仿真。
"""

from __future__ import annotations

import logging
import time
from typing import Optional

logger = logging.getLogger(__name__)


class PhotoPainterHardware:
    # PhotoPainter PCB 固定引脚定义（BCM 编码）
    RST_PIN = 17   # 物理引脚 11
    DC_PIN = 25    # 物理引脚 22
    CS_PIN = 8     # 物理引脚 24 (SPI0 CE0，由硬件自动控制)
    BUSY_PIN = 24  # 物理引脚 18
    PWR_PIN = 27   # 物理引脚 13 (PhotoPainter 专用！)
    MOSI_PIN = 10  # 物理引脚 19
    SCLK_PIN = 11  # 物理引脚 23

    SPI_BUS = 0
    SPI_DEVICE = 0
    SPI_MAX_SPEED_HZ = 4_000_000
    SPI_CHUNK_SIZE = 4096

    def __init__(self) -> None:
        self._initialized = False
        self._spi = None
        self._pin_factory = None
        self._owns_global_factory = False
        self._gpio_rst = None
        self._gpio_dc = None
        self._gpio_pwr = None
        self._gpio_busy = None

    @staticmethod
    def _create_pin_factory(gpiozero_mod):
        """
        为本次刷屏创建独立的 gpiozero pin_factory（Debian 12/13 下为 LGPIOFactory），
        以便 module_exit() 时彻底调用 factory.close() -> lgpio.gpiochip_close()，
        防止长驻进程（inktime-panel）持续占用 /dev/gpiochip0 导致定时任务报 'GPIO busy'。
        """
        default_creator = getattr(gpiozero_mod.Device, "_default_pin_factory", None)
        if callable(default_creator):
            try:
                factory = default_creator()
                if factory is not None:
                    return factory, False
            except Exception as exc:
                logger.debug("创建独立 pin_factory 失败，回退默认 factory: %s", exc)
        return None, True

    def module_init(self) -> int:
        if self._initialized:
            return 0

        import gpiozero
        import spidev

        try:
            factory, uses_global = self._create_pin_factory(gpiozero)
            self._pin_factory = factory
            self._owns_global_factory = uses_global

            kwargs = {"pin_factory": factory} if factory is not None else {}
            self._gpio_rst = gpiozero.LED(self.RST_PIN, **kwargs)
            self._gpio_dc = gpiozero.LED(self.DC_PIN, **kwargs)
            self._gpio_pwr = gpiozero.LED(self.PWR_PIN, **kwargs)
            self._gpio_busy = gpiozero.Button(self.BUSY_PIN, pull_up=False, **kwargs)

            # 上电使能电子纸 5V 电源通路
            self._gpio_pwr.on()

            self._spi = spidev.SpiDev()
            self._spi.open(self.SPI_BUS, self.SPI_DEVICE)
            self._spi.max_speed_hz = self.SPI_MAX_SPEED_HZ
            self._spi.mode = 0b00

            self._initialized = True
            logger.debug("PhotoPainter SPI/GPIO initialized (PWR=BCM%d)", self.PWR_PIN)
            return 0
        except Exception:
            self.module_exit(cleanup=True)
            raise

    def digital_write(self, pin: int, value: int) -> None:
        target = None
        if pin == self.RST_PIN:
            target = self._gpio_rst
        elif pin == self.DC_PIN:
            target = self._gpio_dc
        elif pin == self.PWR_PIN:
            target = self._gpio_pwr
        elif pin == self.CS_PIN:
            # CS 由硬件 spidev0.0 自动拉低/拉高
            return

        if target is None:
            return
        if value:
            target.on()
        else:
            target.off()

    def digital_read(self, pin: int) -> int:
        if pin == self.BUSY_PIN and self._gpio_busy is not None:
            return int(self._gpio_busy.value)
        if pin == self.RST_PIN and self._gpio_rst is not None:
            return int(self._gpio_rst.value)
        if pin == self.DC_PIN and self._gpio_dc is not None:
            return int(self._gpio_dc.value)
        if pin == self.PWR_PIN and self._gpio_pwr is not None:
            return int(self._gpio_pwr.value)
        return 0

    @staticmethod
    def delay_ms(delay_ms: float) -> None:
        time.sleep(delay_ms / 1000.0)

    def spi_writebyte(self, data) -> None:
        if self._spi is None:
            raise RuntimeError("SPI 尚未初始化")
        self._spi.writebytes(list(data))

    def spi_writebyte2(self, data: bytes | bytearray | memoryview) -> None:
        if self._spi is None:
            raise RuntimeError("SPI 尚未初始化")
        view = memoryview(data)
        chunk = self.SPI_CHUNK_SIZE
        for offset in range(0, len(view), chunk):
            self._spi.writebytes2(view[offset : offset + chunk])

    def module_exit(self, cleanup: bool = True) -> None:
        has_any_resource = any(
            x is not None
            for x in (
                self._spi,
                self._gpio_rst,
                self._gpio_dc,
                self._gpio_pwr,
                self._gpio_busy,
                self._pin_factory,
            )
        )
        if not self._initialized and not has_any_resource:
            return

        logger.debug("Closing SPI and powering down e-Paper (PWR=BCM%d -> LOW)", self.PWR_PIN)
        try:
            if self._spi is not None:
                self._spi.close()
        except Exception as exc:
            logger.warning("SPI close error: %s", exc)
        finally:
            self._spi = None

        for dev in (self._gpio_rst, self._gpio_dc, self._gpio_pwr):
            if dev is not None:
                try:
                    dev.off()
                except Exception:
                    pass

        if cleanup:
            for dev in (self._gpio_rst, self._gpio_dc, self._gpio_pwr, self._gpio_busy):
                if dev is not None:
                    try:
                        dev.close()
                    except Exception:
                        pass
            self._gpio_rst = None
            self._gpio_dc = None
            self._gpio_pwr = None
            self._gpio_busy = None

            # 彻底关闭 pin_factory（调用 lgpio.gpiochip_close 释放 /dev/gpiochip0），
            # 避免跨进程（inktime-panel 与 inktime-refresh.timer）互相报 'GPIO busy'
            if self._pin_factory is not None:
                try:
                    self._pin_factory.close()
                except Exception as exc:
                    logger.debug("关闭独立 pin_factory 异常: %s", exc)
                finally:
                    self._pin_factory = None
            elif self._owns_global_factory:
                try:
                    import gpiozero

                    global_factory = getattr(gpiozero.Device, "pin_factory", None)
                    if global_factory is not None:
                        global_factory.close()
                        gpiozero.Device.pin_factory = None
                except Exception as exc:
                    logger.debug("关闭全局 pin_factory 异常: %s", exc)
                finally:
                    self._owns_global_factory = False

        self._initialized = False
