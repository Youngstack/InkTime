# -*- coding: utf-8 -*-
"""
Waveshare 7.3 寸 Spectra 6 (E6) 全彩墨水屏驱动封装（适配 RPi Zero PhotoPainter）：
- 完整保留 Waveshare 官方 epd7in3e 初始化指令序列
- 支持直写 192,000 字节 4bpp 缓冲（杜绝二次抖动）
- 支持 <1ms 零依赖 180° 显存翻转
- 内置 BUSY 超时保护、上下文管理器自动休眠断电，以及 MockEPD7in3E 仿真器
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Optional

from PIL import Image

from .epdconfig import PhotoPainterHardware

logger = logging.getLogger(__name__)

EPD_WIDTH = 800
EPD_HEIGHT = 480
EPD_4BPP_BYTES = (EPD_WIDTH * EPD_HEIGHT) // 2  # 192,000 bytes

# 合法 E6 硬件 4-bit 索引：0黑 1白 2黄 3红 5蓝 6绿（4 保留不用）
VALID_E6_NIBBLES = frozenset((0, 1, 2, 3, 5, 6))
E6_HW_INDICES = (0, 1, 2, 3, 5, 6)

E6_PALETTE_CALIBRATED = (
    (25, 30, 33),     # 0 Black
    (232, 232, 232),  # 1 White
    (239, 222, 68),   # 2 Yellow
    (178, 19, 24),    # 3 Red
    (33, 87, 186),    # 5 Blue
    (18, 95, 32),     # 6 Green
)
E6_PALETTE_STANDARD = (
    (0, 0, 0),
    (255, 255, 255),
    (255, 255, 0),
    (255, 0, 0),
    (0, 0, 255),
    (0, 255, 0),
)

_HW_TO_RGB_CALIBRATED = dict(zip(E6_HW_INDICES, E6_PALETTE_CALIBRATED))
_HW_TO_RGB_STANDARD = dict(zip(E6_HW_INDICES, E6_PALETTE_STANDARD))
_SWAP_NIBBLE_TABLE = bytes(((b & 0x0F) << 4) | (b >> 4) for b in range(256))


def rotate_4bpp_180(raw_4bpp: bytes) -> bytes:
    """对 800x480 4bpp 显存数据执行精确 180° 旋转。"""
    if len(raw_4bpp) != EPD_4BPP_BYTES:
        raise ValueError(f"4bpp 数据长度应为 {EPD_4BPP_BYTES}，当前 {len(raw_4bpp)}")
    return raw_4bpp[::-1].translate(_SWAP_NIBBLE_TABLE)


def decode_4bpp_to_rgb(raw_4bpp: bytes, palette_mode: str = "calibrated") -> Image.Image:
    """将 192,000 字节 4bpp 数据解码为 800x480 RGB 图像（供仿真与校验）。"""
    if len(raw_4bpp) != EPD_4BPP_BYTES:
        raise ValueError(f"4bpp 数据长度应为 {EPD_4BPP_BYTES}，当前 {len(raw_4bpp)}")
    cmap = _HW_TO_RGB_CALIBRATED if palette_mode == "calibrated" else _HW_TO_RGB_STANDARD
    rgb = bytearray(EPD_WIDTH * EPD_HEIGHT * 3)
    pos = 0
    for byte in raw_4bpp:
        r0, g0, b0 = cmap.get((byte >> 4) & 0x0F, (255, 255, 255))
        r1, g1, b1 = cmap.get(byte & 0x0F, (255, 255, 255))
        rgb[pos] = r0
        rgb[pos + 1] = g0
        rgb[pos + 2] = b0
        rgb[pos + 3] = r1
        rgb[pos + 4] = g1
        rgb[pos + 5] = b1
        pos += 6
    return Image.frombytes("RGB", (EPD_WIDTH, EPD_HEIGHT), bytes(rgb))


def pil_to_4bpp(image: Image.Image, already_dithered: bool = False, palette_mode: str = "calibrated") -> bytes:
    """
    将 PIL 图像转为 epd7in3e 所需的 192,000 字节 4bpp 缓冲。
    - 自动将 480x800 竖屏逆时针旋转 90° 匹配 800x480 物理面板
    - already_dithered=True 时关闭抖动，避免二次抖动导致画面发脏
    """
    imw, imh = image.size
    if (imw, imh) == (EPD_WIDTH, EPD_HEIGHT):
        panel_img = image
    elif (imw, imh) == (EPD_HEIGHT, EPD_WIDTH):
        panel_img = image.rotate(90, expand=True)
    else:
        raise ValueError(f"图像尺寸 {image.size} 不匹配 {(EPD_WIDTH, EPD_HEIGHT)} 或 {(EPD_HEIGHT, EPD_WIDTH)}")

    palette = E6_PALETTE_CALIBRATED if palette_mode == "calibrated" else E6_PALETTE_STANDARD
    pal_img = Image.new("P", (1, 1))
    flat = []
    for r, g, b in palette:
        flat.extend((r, g, b))
    pal_img.putpalette(flat)

    dither = Image.Dither.NONE if already_dithered else Image.Dither.FLOYDSTEINBERG
    q = panel_img.convert("RGB").quantize(palette=pal_img, dither=dither)
    raw = q.tobytes()
    hw_map = bytes(E6_HW_INDICES)
    mapped = bytes(hw_map[b] if b < 6 else 1 for b in raw)
    return bytes((a << 4) | b for a, b in zip(mapped[0::2], mapped[1::2]))


class EPD7in3E:
    """Waveshare RPi Zero PhotoPainter 7.3 寸 E6 六色屏真机驱动。"""

    def __init__(
        self,
        hw: Optional[PhotoPainterHardware] = None,
        busy_timeout_sec: float = 45.0,
    ) -> None:
        self.hw = hw or PhotoPainterHardware()
        self.width = EPD_WIDTH
        self.height = EPD_HEIGHT
        self.busy_timeout_sec = busy_timeout_sec
        self._awake = False

    def __enter__(self) -> "EPD7in3E":
        self.init()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        try:
            self.sleep()
        except Exception as exc:
            logger.warning("EPD sleep failed during cleanup: %s", exc)
            self.hw.module_exit(cleanup=True)

    def reset(self) -> None:
        self.hw.digital_write(self.hw.RST_PIN, 1)
        self.hw.delay_ms(20)
        self.hw.digital_write(self.hw.RST_PIN, 0)
        self.hw.delay_ms(2)
        self.hw.digital_write(self.hw.RST_PIN, 1)
        self.hw.delay_ms(20)

    def send_command(self, command: int) -> None:
        self.hw.digital_write(self.hw.DC_PIN, 0)
        self.hw.digital_write(self.hw.CS_PIN, 0)
        self.hw.spi_writebyte([command])
        self.hw.digital_write(self.hw.CS_PIN, 1)

    def send_data(self, data: int) -> None:
        self.hw.digital_write(self.hw.DC_PIN, 1)
        self.hw.digital_write(self.hw.CS_PIN, 0)
        self.hw.spi_writebyte([data])
        self.hw.digital_write(self.hw.CS_PIN, 1)

    def send_data2(self, data: bytes | bytearray) -> None:
        self.hw.digital_write(self.hw.DC_PIN, 1)
        self.hw.digital_write(self.hw.CS_PIN, 0)
        self.hw.spi_writebyte2(data)
        self.hw.digital_write(self.hw.CS_PIN, 1)

    def read_busy_high(self) -> None:
        """等待 BUSY 引脚拉高（0=忙，1=空闲），带超时保护防止死等。"""
        deadline = time.monotonic() + self.busy_timeout_sec
        while self.hw.digital_read(self.hw.BUSY_PIN) == 0:
            if time.monotonic() > deadline:
                raise TimeoutError(
                    f"等待电子纸 BUSY 释放超时（>{self.busy_timeout_sec:.0f}s），请检查排线与 PWR_PIN=BCM27"
                )
            self.hw.delay_ms(10)

    def turn_on_display(self) -> None:
        self.send_command(0x04)  # POWER_ON
        self.read_busy_high()

        self.send_command(0x12)  # DISPLAY_REFRESH
        self.send_data(0x00)
        self.read_busy_high()

        self.send_command(0x02)  # POWER_OFF
        self.send_data(0x00)
        self.read_busy_high()

    def init(self) -> int:
        if self.hw.module_init() != 0:
            return -1

        self.reset()
        self.read_busy_high()
        self.hw.delay_ms(30)

        # Waveshare epd7in3e 官方初始化寄存器序列
        self.send_command(0xAA)
        for b in (0x49, 0x55, 0x20, 0x08, 0x09, 0x18):
            self.send_data(b)

        self.send_command(0x01)
        self.send_data(0x3F)

        self.send_command(0x00)
        self.send_data(0x5F)
        self.send_data(0x69)

        self.send_command(0x03)
        for b in (0x00, 0x54, 0x00, 0x44):
            self.send_data(b)

        self.send_command(0x05)
        for b in (0x40, 0x1F, 0x1F, 0x2C):
            self.send_data(b)

        self.send_command(0x06)
        for b in (0x6F, 0x1F, 0x17, 0x49):
            self.send_data(b)

        self.send_command(0x08)
        for b in (0x6F, 0x1F, 0x1F, 0x22):
            self.send_data(b)

        self.send_command(0x30)
        self.send_data(0x03)

        self.send_command(0x50)
        self.send_data(0x3F)

        self.send_command(0x60)
        self.send_data(0x02)
        self.send_data(0x00)

        self.send_command(0x61)  # 800 x 480 (0x0320 x 0x01E0)
        for b in (0x03, 0x20, 0x01, 0xE0):
            self.send_data(b)

        self.send_command(0x84)
        self.send_data(0x01)

        self.send_command(0xE3)
        self.send_data(0x2F)

        self.send_command(0x04)
        self.read_busy_high()
        self._awake = True
        return 0

    def display_4bpp(self, raw_4bpp: bytes, rotate_180: bool = False) -> None:
        if len(raw_4bpp) != EPD_4BPP_BYTES:
            raise ValueError(f"期望 {EPD_4BPP_BYTES} 字节 4bpp 图像，收到 {len(raw_4bpp)} 字节")
        payload = rotate_4bpp_180(raw_4bpp) if rotate_180 else raw_4bpp
        self.send_command(0x10)
        self.send_data2(payload)
        self.turn_on_display()

    def display_pil_image(
        self,
        image: Image.Image,
        rotate_180: bool = False,
        already_dithered: bool = False,
        palette_mode: str = "calibrated",
    ) -> None:
        raw = pil_to_4bpp(image, already_dithered=already_dithered, palette_mode=palette_mode)
        self.display_4bpp(raw, rotate_180=rotate_180)

    def clear(self, color: int = 0x11) -> None:
        self.send_command(0x10)
        self.send_data2(bytes([color]) * EPD_4BPP_BYTES)
        self.turn_on_display()

    def sleep(self) -> None:
        if self._awake:
            try:
                self.send_command(0x07)  # DEEP_SLEEP
                self.send_data(0xA5)
                self.hw.delay_ms(1500)
            finally:
                self._awake = False
        self.hw.module_exit(cleanup=True)


class MockEPD7in3E:
    """无树莓派硬件时的仿真驱动：严格校验 4bpp 数据并输出仿真 PNG 便于开发验收。"""

    def __init__(self, output_dir: Optional[Path] = None) -> None:
        self.width = EPD_WIDTH
        self.height = EPD_HEIGHT
        self.output_dir = Path(output_dir) if output_dir else Path("./output/mock_epd")
        self.init_count = 0
        self.display_count = 0
        self.clear_count = 0
        self.sleep_count = 0
        self.last_payload: Optional[bytes] = None
        self.last_png_path: Optional[Path] = None

    def __enter__(self) -> "MockEPD7in3E":
        self.init()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.sleep()

    def init(self) -> int:
        self.init_count += 1
        self.output_dir.mkdir(parents=True, exist_ok=True)
        return 0

    def display_4bpp(self, raw_4bpp: bytes, rotate_180: bool = False) -> None:
        if len(raw_4bpp) != EPD_4BPP_BYTES:
            raise ValueError(f"期望 {EPD_4BPP_BYTES} 字节 4bpp 图像，收到 {len(raw_4bpp)} 字节")
        payload = rotate_4bpp_180(raw_4bpp) if rotate_180 else raw_4bpp

        # 严格校验所有像素均属于 E6 合法色板索引
        for b in payload:
            if ((b >> 4) & 0x0F) not in VALID_E6_NIBBLES or (b & 0x0F) not in VALID_E6_NIBBLES:
                raise ValueError(f"发现非法 E6 像素字节: 0x{b:02X}")

        self.last_payload = payload
        self.display_count += 1
        out_png = self.output_dir / "mock_epd_screen.png"
        decode_4bpp_to_rgb(payload).save(out_png, format="PNG")
        self.last_png_path = out_png
        logger.info("[MockEPD] Simulated display #%d -> %s", self.display_count, out_png)

    def display_pil_image(
        self,
        image: Image.Image,
        rotate_180: bool = False,
        already_dithered: bool = False,
        palette_mode: str = "calibrated",
    ) -> None:
        raw = pil_to_4bpp(image, already_dithered=already_dithered, palette_mode=palette_mode)
        self.display_4bpp(raw, rotate_180=rotate_180)

    def clear(self, color: int = 0x11) -> None:
        self.clear_count += 1
        self.last_payload = bytes([color]) * EPD_4BPP_BYTES
        out_png = self.output_dir / "mock_epd_screen.png"
        decode_4bpp_to_rgb(self.last_payload).save(out_png, format="PNG")
        self.last_png_path = out_png
        logger.info("[MockEPD] Simulated clear #%d", self.clear_count)

    def sleep(self) -> None:
        self.sleep_count += 1


def create_epd(simulate: bool = False, mock_output_dir: Optional[Path] = None):
    if simulate:
        return MockEPD7in3E(output_dir=mock_output_dir)
    return EPD7in3E()
