#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Spectra 6 (E6) 彩色墨水屏独立文字渲染与字体管理模块（V2）：
- 图片层与文字层彻底解耦：文字在屏幕原生像素网格上独立渲染为 1-bit mask，
  在照片完成六色量化/抖动后再以 E6 原生调色板索引直接合成，禁止二次缩放或抖动。
- 内置 5 种可切换渲染后端：
  1. legacy        : 原有 Pillow 灰度渲染 + 阈值二值化（基线兼容/回退通道）
  2. pillow_mono   : Pillow 原生 1-bit 单色栅格化（draw.fontmode="1"）
  3. freetype_mono : FreeType FT_LOAD_TARGET_MONO 单色 Hinting 栅格化，精确处理
                     advance / bearing / baseline / pitch 与逐字回退链，不做全局膨胀
  4. supersample   : 2x / 4x / 8x 超采样 + BOX 面积平均下采样 + 覆盖率二值化
  5. bitmap        : 原生点阵字体渲染（sbit / PCF / BDF / 像素网格字库），优先原生字号，
                     仅允许整数倍最近邻放大，杜绝非整数倍缩放畸变
- 内置可配置 Typography System 与 FontRegistry，支持按语义角色独立设置字体、字号、
  字重、行距、字距、渲染模式、阈值与 E6 调色板前景色索引。
"""

from __future__ import annotations

import copy
import dataclasses
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFont

try:
    import freetype  # type: ignore

    HAS_FREETYPE = True
except Exception:  # pragma: no cover - optional runtime fallback
    freetype = None  # type: ignore
    HAS_FREETYPE = False

logger = logging.getLogger("inktime.text")

ROOT_DIR = Path(__file__).resolve().parent

VALID_TEXT_MODES: Tuple[str, ...] = (
    "legacy",
    "pillow_mono",
    "freetype_mono",
    "supersample",
    "bitmap",
)
VALID_SUPERSAMPLE_SCALES: Tuple[int, ...] = (2, 4, 8)
VALID_E6_LOGICAL_INDICES = frozenset((0, 1, 2, 3, 4, 5))

# 避首标点集合（非 legacy 换行优化使用，避免行首孤立标点）
_NO_START_PUNCT = frozenset("，。！？、：；）》」』】.,!?;:)]}%·…—")


class UnsupportedBitmapSizeError(ValueError):
    """点阵字体在严格模式下遇到非原生且非整数倍字号时抛出。"""


# ========== 字体元数据、许可证核查与注册表 ==========

@dataclasses.dataclass(frozen=True)
class FontSpec:
    """已登记字体的结构化元数据。"""

    key: str
    family: str
    weight: str
    path: Path
    face_index: int = 0
    font_format: str = "ttf"
    license_name: str = "unknown"
    is_bitmap: bool = False
    native_sizes: Tuple[int, ...] = ()
    source: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "family": self.family,
            "weight": self.weight,
            "path": str(self.path),
            "face_index": self.face_index,
            "format": self.font_format,
            "license": self.license_name,
            "is_bitmap": self.is_bitmap,
            "native_sizes": list(self.native_sizes),
            "source": self.source,
        }


# 已知开源候选字体的许可证与原生点阵网格知识库（不擅自内置来源不明字体）
KNOWN_FONT_METADATA: Tuple[Dict[str, Any], ...] = (
    {
        "match": ("lxgwwenkaigbscreen", "lxgwwenkaiscreen"),
        "key": "lxgw_wenkai_screen",
        "family": "LXGW WenKai Screen",
        "weight": "Screen",
        "license": "SIL Open Font License 1.1",
        "is_bitmap": False,
        "native_sizes": (),
        "source": "https://github.com/lxgw/LxgwWenKai-Screen",
    },
    {
        "match": ("lxgwwenkai-medium", "lxgwwenkaigb-medium", "lxgwwenkailite-medium"),
        "key": "lxgw_wenkai_medium",
        "family": "LXGW WenKai",
        "weight": "Medium",
        "license": "SIL Open Font License 1.1",
        "is_bitmap": False,
        "native_sizes": (),
        "source": "https://github.com/lxgw/LxgwWenKai",
    },
    {
        "match": ("lxgwwenkai-regular", "lxgwwenkaigb-regular", "lxgwwenkailite-regular", "lxgwwenkai"),
        "key": "lxgw_wenkai_regular",
        "family": "LXGW WenKai",
        "weight": "Regular",
        "license": "SIL Open Font License 1.1",
        "is_bitmap": False,
        "native_sizes": (),
        "source": "https://github.com/lxgw/LxgwWenKai",
    },
    {
        "match": ("notosanssc-medium", "notosanscjk-medium", "notosanscjksc-medium"),
        "key": "noto_sans_sc_medium",
        "family": "Noto Sans SC",
        "weight": "Medium",
        "license": "SIL Open Font License 1.1",
        "is_bitmap": False,
        "native_sizes": (),
        "source": "https://github.com/notofonts/noto-cjk",
    },
    {
        "match": ("notosanssc-regular", "notosanscjk-regular", "notosanscjksc-regular"),
        "key": "noto_sans_sc_regular",
        "family": "Noto Sans SC",
        "weight": "Regular",
        "license": "SIL Open Font License 1.1",
        "is_bitmap": False,
        "native_sizes": (),
        "source": "https://github.com/notofonts/noto-cjk",
    },
    {
        "match": ("notosanssc-bold", "notosanscjk-bold"),
        "key": "noto_sans_sc_bold",
        "family": "Noto Sans SC",
        "weight": "Bold",
        "license": "SIL Open Font License 1.1",
        "is_bitmap": False,
        "native_sizes": (),
        "source": "https://github.com/notofonts/noto-cjk",
    },
    {
        "match": ("chillbitmap_16px", "chillbitmap16", "chillbitmap-16"),
        "key": "chillbitmap_16px",
        "family": "ChillBitmap 16px",
        "weight": "Bitmap",
        "license": "SIL Open Font License 1.1 & GPLv2+FE",
        "is_bitmap": True,
        "native_sizes": (16,),
        "source": "https://github.com/Warren2060/ChillBitmap",
    },
    {
        "match": ("wqy-zenhei",),
        "key": "wqy_zenhei_sharp",
        "family": "WenQuanYi Zen Hei Sharp",
        "weight": "Bitmap",
        "license": "GPLv2 with Font Embedding Exception",
        "is_bitmap": True,
        "native_sizes": (12, 13, 14, 15, 16),
        "source": "http://wenq.org/wqy2/ (Debian fonts-wqy-zenhei)",
    },
    {
        "match": ("wenquanyi_12pt", "wenquanyi_13pt", "wqy-bitmap", "wenquanyi"),
        "key": "wqy_bitmap",
        "family": "WenQuanYi Bitmap Song",
        "weight": "Bitmap",
        "license": "GPLv2 with Font Embedding Exception",
        "is_bitmap": True,
        "native_sizes": (12, 13, 14, 15, 16),
        "source": "http://wenq.org/wqy2/",
    },
    {
        "match": ("unifont",),
        "key": "unifont_16px",
        "family": "GNU Unifont",
        "weight": "Bitmap",
        "license": "SIL OFL 1.1 / GPLv2+FE",
        "is_bitmap": True,
        "native_sizes": (16,),
        "source": "https://unifoundry.com/unifont/",
    },
)


def _infer_known_metadata(path: Path) -> Optional[Dict[str, Any]]:
    stem = path.name.lower()
    for entry in KNOWN_FONT_METADATA:
        if any(token in stem for token in entry["match"]):
            return entry
    return None


def inspect_font_file(path: Path, preferred_subfamily: str = "") -> List[FontSpec]:
    """
    检查字体文件格式、TTC 子字体索引与内嵌点阵尺寸。
    - 对 .ttc（如 NotoSansCJK-Regular.ttc / wqy-zenhei.ttc）自动探测所有子面，
      优先标记 SC（简体中文）与 Sharp（内嵌点阵）。
    """
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        return []

    ext = p.suffix.lower().lstrip(".") or "ttf"
    known = _infer_known_metadata(p)
    specs: List[FontSpec] = []

    if HAS_FREETYPE:
        try:
            f0 = freetype.Face(str(p), 0)
            num_faces = max(1, int(getattr(f0, "num_faces", 1) or 1))
            for idx in range(num_faces):
                fi = f0 if idx == 0 else freetype.Face(str(p), idx)
                fam = (fi.family_name or b"").decode("utf-8", errors="ignore").strip() or p.stem
                sty = (fi.style_name or b"").decode("utf-8", errors="ignore").strip() or "Regular"
                strikes = tuple(
                    sorted(
                        {
                            int(s.y_ppem >> 6) if (s.y_ppem >> 6) > 0 else int(s.height)
                            for s in getattr(fi, "available_sizes", [])
                            if int(s.height) > 0
                        }
                    )
                )
                is_sharp_or_bitmap = bool(strikes) or (ext in ("pcf", "bdf", "fnt", "pil"))
                native_sizes = strikes
                if not native_sizes and known and known.get("is_bitmap") and num_faces == 1:
                    is_sharp_or_bitmap = True
                    native_sizes = tuple(known.get("native_sizes") or ())

                fam_l = fam.lower()
                # 针对 TTC 仅对实际需要的子面生成简洁 key
                if "zen hei sharp" in fam_l:
                    key = "wqy_zenhei_sharp"
                    is_sharp_or_bitmap = True
                    native_sizes = strikes or (12, 13, 14, 15, 16)
                elif "zen hei mono" in fam_l:
                    key = "wqy_zenhei_mono"
                elif "zen hei" in fam_l:
                    key = "wqy_zenhei_regular"
                elif "noto sans cjk sc" in fam_l:
                    key = f"noto_sans_sc_{sty.lower()}"
                elif "noto serif cjk sc" in fam_l:
                    key = f"noto_serif_sc_{sty.lower()}"
                elif known and num_faces == 1:
                    key = known["key"]
                else:
                    slug = f"{fam}_{sty}".lower().replace(" ", "_").replace("-", "_")
                    key = f"{slug}_{idx}" if num_faces > 1 else slug

                if preferred_subfamily and preferred_subfamily.lower() not in fam_l:
                    continue

                specs.append(
                    FontSpec(
                        key=key,
                        family=fam,
                        weight=sty,
                        path=p,
                        face_index=idx,
                        font_format=ext,
                        license_name=str(known["license"]) if known else "system/user-provided",
                        is_bitmap=is_sharp_or_bitmap,
                        native_sizes=native_sizes,
                        source=str(known["source"]) if known else str(p.parent),
                    )
                )
            return specs
        except Exception as exc:
            logger.debug("FreeType 检查字体失败 %s: %s", p, exc)

    # 无 FreeType 时的轻量降级检查
    key = known["key"] if known else p.stem.lower().replace("-", "_").replace(" ", "_")
    specs.append(
        FontSpec(
            key=key,
            family=known["family"] if known else p.stem,
            weight=known["weight"] if known else "Regular",
            path=p,
            face_index=0,
            font_format=ext,
            license_name=str(known["license"]) if known else "system/user-provided",
            is_bitmap=bool(known["is_bitmap"]) if known else (ext in ("pcf", "bdf")),
            native_sizes=tuple(known["native_sizes"]) if known else (),
            source=str(known["source"]) if known else str(p.parent),
        )
    )
    return specs


def detect_preferred_face_index(font_path: Path, prefer_bitmap: bool = False) -> int:
    """
    自动为 .ttc 选择最适合简体中文或点阵渲染的 face_index：
    - 避免 NotoSansCJK-*.ttc 默认落到 face[0]=JP（日文字形）
    - 点阵模式下自动命中 wqy-zenhei.ttc 的 face[2]=WenQuanYi Zen Hei Sharp
    """
    p = Path(font_path)
    if p.suffix.lower() != ".ttc":
        return 0
    specs = inspect_font_file(p)
    if not specs:
        return 0
    if prefer_bitmap:
        for sp in specs:
            if sp.is_bitmap and sp.native_sizes:
                return sp.face_index
    for sp in specs:
        fam_l = sp.family.lower()
        if " cjk sc" in fam_l and "mono" not in fam_l:
            return sp.face_index
    for sp in specs:
        if " sc" in sp.family.lower():
            return sp.face_index
    return 0


class FontRegistry:
    """可配置的字体注册与搜索表（支持别名解析、许可证清单与安全回退）。"""

    DEFAULT_SYSTEM_CANDIDATES: Tuple[str, ...] = (
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Medium.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/opentype/unifont/unifont.otf",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/System/Library/Fonts/PingFang.ttc",
        "C:/Windows/Fonts/msyh.ttc",
    )

    def __init__(self, search_dirs: Optional[Sequence[Path]] = None) -> None:
        self._specs: Dict[str, FontSpec] = {}
        dirs: List[Path] = []
        if search_dirs:
            dirs.extend(Path(d).expanduser() for d in search_dirs)
        for default_dir in (
            Path("/data/fonts"),
            ROOT_DIR / "resources" / "fonts",
            ROOT_DIR / "resource" / "fonts",
        ):
            if default_dir not in dirs:
                dirs.append(default_dir)
        self.search_dirs = dirs
        self.refresh()

    def refresh(self) -> None:
        self._specs.clear()
        seen_files: set[Path] = set()

        for folder in self.search_dirs:
            if not folder.is_dir():
                continue
            for ext in ("*.ttf", "*.otf", "*.ttc", "*.pcf", "*.pcf.gz", "*.bdf"):
                for fp in sorted(folder.glob(ext)):
                    res = fp.resolve()
                    if res not in seen_files:
                        seen_files.add(res)
                        self.register_file(res)

        for sys_path in self.DEFAULT_SYSTEM_CANDIDATES:
            p = Path(sys_path)
            if p.is_file():
                res = p.resolve()
                if res not in seen_files:
                    seen_files.add(res)
                    self.register_file(res)

    def register_file(self, path: Path) -> List[FontSpec]:
        added = inspect_font_file(path)
        for sp in added:
            # 优先保留先发现的目录（用户 /data/fonts 优先于系统目录）
            if sp.key not in self._specs:
                self._specs[sp.key] = sp
        return added

    def list_fonts(self) -> List[FontSpec]:
        return list(self._specs.values())

    def get(self, key: str) -> Optional[FontSpec]:
        return self._specs.get(key)

    def resolve(
        self,
        font_ref: Optional[str | Path],
        face_index: Optional[int] = None,
        prefer_bitmap: bool = False,
    ) -> Optional[FontSpec]:
        """将逻辑字体名或文件路径解析为 FontSpec。"""
        if font_ref is None or str(font_ref).strip() == "":
            return None

        ref_str = str(font_ref).strip()
        if ref_str in self._specs:
            sp = self._specs[ref_str]
            if face_index is not None and face_index != sp.face_index:
                return dataclasses.replace(sp, face_index=face_index)
            return sp

        p = Path(ref_str).expanduser()
        if not p.is_absolute():
            # 先在 search_dirs 查找文件名，再相对 ROOT_DIR 查找
            for folder in self.search_dirs:
                cand = folder / p
                if cand.is_file():
                    p = cand
                    break
            else:
                cand_root = (ROOT_DIR / p).resolve()
                if cand_root.is_file():
                    p = cand_root

        if p.is_file():
            specs = inspect_font_file(p)
            if not specs:
                return None
            if face_index is not None:
                for sp in specs:
                    if sp.face_index == face_index:
                        return sp
                return dataclasses.replace(specs[0], face_index=face_index)
            auto_idx = detect_preferred_face_index(p, prefer_bitmap=prefer_bitmap)
            for sp in specs:
                if sp.face_index == auto_idx:
                    return sp
            return specs[0]

        return None

    def default_fallback_chain(self, primary: Optional[FontSpec] = None) -> List[FontSpec]:
        """构建默认中文/数字/标点逐字回退链，避免出现缺字豆腐块。"""
        preferred_keys = (
            "noto_sans_sc_regular",
            "noto_serif_sc_regular",
            "wqy_zenhei_regular",
            "wqy_zenhei_sharp",
            "unifont_16px",
        )
        chain: List[FontSpec] = []
        seen = {(primary.path, primary.face_index)} if primary else set()
        for k in preferred_keys:
            sp = self._specs.get(k)
            if sp and (sp.path, sp.face_index) not in seen:
                chain.append(sp)
                seen.add((sp.path, sp.face_index))
        return chain


# ========== Typography System 语义配置 ==========

@dataclasses.dataclass
class TextStyle:
    """单个语义角色的完整排版与渲染参数。"""

    font: Optional[str | Path] = None
    face_index: Optional[int] = None
    size: int = 22
    weight: str = "regular"
    line_height: Optional[int] = None
    letter_spacing: int = 0
    mode: str = "legacy"
    threshold: Optional[int] = None
    supersample_scale: int = 4
    color_index: int = 0       # E6 逻辑索引 0=黑
    bg_color_index: int = 1    # E6 逻辑索引 1=白
    fallback_fonts: Tuple[str, ...] = ()
    strict_bitmap_size: bool = False

    def normalized(self) -> "TextStyle":
        mode = str(self.mode or "legacy").strip().lower()
        if mode not in VALID_TEXT_MODES:
            mode = "legacy"
        ss = int(self.supersample_scale or 4)
        if ss not in VALID_SUPERSAMPLE_SCALES:
            ss = 4
        if self.threshold is None:
            thr = 128 if mode == "supersample" else 165
        else:
            thr = max(1, min(254, int(self.threshold)))
        fg = int(self.color_index)
        bg = int(self.bg_color_index)
        if fg not in VALID_E6_LOGICAL_INDICES:
            raise ValueError(f"非法 E6 前景色索引: {fg}，必须位于 0..5")
        if bg not in VALID_E6_LOGICAL_INDICES:
            raise ValueError(f"非法 E6 背景色索引: {bg}，必须位于 0..5")
        sz = max(6, int(self.size))
        lh = int(self.line_height) if self.line_height is not None else sz + 4
        return TextStyle(
            font=self.font,
            face_index=self.face_index,
            size=sz,
            weight=str(self.weight or "regular"),
            line_height=max(sz, lh),
            letter_spacing=int(self.letter_spacing or 0),
            mode=mode,
            threshold=thr,
            supersample_scale=ss,
            color_index=fg,
            bg_color_index=bg,
            fallback_fonts=tuple(str(x) for x in (self.fallback_fonts or ()) if str(x).strip()),
            strict_bitmap_size=bool(self.strict_bitmap_size),
        )


DEFAULT_TYPOGRAPHY_PRESET: Dict[str, Dict[str, Any]] = {
    "caption_single": {
        "size": 22,
        "line_height": 26,
        "letter_spacing": 0,
        "color_index": 0,
    },
    "caption_multi": {
        "size": 19,
        "line_height": 22,
        "letter_spacing": 0,
        "color_index": 0,
    },
    "meta_date": {
        "size": 18,
        "size_compact": 16,
        "line_height": 22,
        "letter_spacing": 0,
        "color_index": 0,
    },
    "meta_location": {
        "size": 18,
        "size_compact": 16,
        "line_height": 22,
        "letter_spacing": 0,
        "color_index": 0,
    },
    "portrait_caption": {
        "size": 22,
        "line_height": 25,
        "letter_spacing": 0,
        "color_index": 0,
    },
    "portrait_meta": {
        "size": 20,
        "line_height": 24,
        "letter_spacing": 0,
        "color_index": 0,
    },
}


@dataclasses.dataclass
class TypographyConfig:
    """完整的相框文字排印配置，支持全局模式一键切换与按角色覆盖。"""

    default_font: Optional[Path] = None
    default_mode: str = "legacy"
    default_threshold: int = 165
    default_supersample_scale: int = 4
    fallback_fonts: Tuple[str, ...] = ()
    bar_bg_color_index: int = 1
    divider_color_index: int = 0
    landscape_bar_height: int = 84
    portrait_bar_height: int = 100
    roles: Dict[str, Dict[str, Any]] = dataclasses.field(
        default_factory=lambda: copy.deepcopy(DEFAULT_TYPOGRAPHY_PRESET)
    )

    @classmethod
    def from_dict(
        cls,
        raw: Optional[Dict[str, Any]] = None,
        *,
        default_font: Optional[Path] = None,
        default_mode: str = "legacy",
        default_threshold: int = 165,
        default_supersample_scale: int = 4,
    ) -> "TypographyConfig":
        data = raw if isinstance(raw, dict) else {}
        roles = copy.deepcopy(DEFAULT_TYPOGRAPHY_PRESET)
        for role_name, base_vals in list(roles.items()):
            override = data.get(role_name)
            if isinstance(override, dict):
                merged = dict(base_vals)
                merged.update(override)
                roles[role_name] = merged

        # 允许用户定义自定义语义角色
        reserved = {
            "default_font",
            "default_mode",
            "default_threshold",
            "default_supersample_scale",
            "fallback_fonts",
            "bar_bg_color_index",
            "divider_color_index",
            "landscape_bar_height",
            "portrait_bar_height",
        }
        for k, v in data.items():
            if k not in reserved and k not in roles and isinstance(v, dict):
                roles[k] = dict(v)

        mode = str(data.get("default_mode", default_mode) or "legacy").strip().lower()
        if mode not in VALID_TEXT_MODES:
            mode = "legacy"

        ss = int(data.get("default_supersample_scale", default_supersample_scale) or 4)
        if ss not in VALID_SUPERSAMPLE_SCALES:
            ss = 4

        df = data.get("default_font", default_font)
        df_path = Path(df).expanduser() if df else None

        return cls(
            default_font=df_path,
            default_mode=mode,
            default_threshold=int(data.get("default_threshold", default_threshold)),
            default_supersample_scale=ss,
            fallback_fonts=tuple(str(x) for x in (data.get("fallback_fonts") or ()) if str(x).strip()),
            bar_bg_color_index=int(data.get("bar_bg_color_index", 1)),
            divider_color_index=int(data.get("divider_color_index", 0)),
            landscape_bar_height=max(48, int(data.get("landscape_bar_height", 84))),
            portrait_bar_height=max(60, int(data.get("portrait_bar_height", 100))),
            roles=roles,
        )

    def style_for(self, role: str, *, compact: bool = False) -> TextStyle:
        spec = self.roles.get(role, {})
        size_val = spec.get("size_compact") if (compact and "size_compact" in spec) else spec.get("size", 20)
        font_val = spec.get("font") if spec.get("font") is not None else self.default_font
        mode_val = spec.get("mode", self.default_mode)
        # supersample 未显式覆盖阈值时，默认采用 128 覆盖率中值（legacy 保持 165 基线）
        if "threshold" in spec:
            thr_val = int(spec["threshold"])
        elif mode_val == "supersample" and self.default_threshold == 165 and self.default_mode == "supersample":
            thr_val = 128
        else:
            thr_val = self.default_threshold

        fb = tuple(spec.get("fallback_fonts") or self.fallback_fonts)
        return TextStyle(
            font=font_val,
            face_index=spec.get("face_index"),
            size=int(size_val),
            weight=str(spec.get("weight", "regular")),
            line_height=spec.get("line_height"),
            letter_spacing=int(spec.get("letter_spacing", 0)),
            mode=str(mode_val),
            threshold=int(thr_val),
            supersample_scale=int(spec.get("supersample_scale", self.default_supersample_scale)),
            color_index=int(spec.get("color_index", 0)),
            bg_color_index=int(spec.get("bg_color_index", self.bar_bg_color_index)),
            fallback_fonts=fb,
            strict_bitmap_size=bool(spec.get("strict_bitmap_size", False)),
        ).normalized()


# ========== 底层字体对象缓存 ==========

@lru_cache(maxsize=64)
def _load_pil_font_cached(path_str: str, size: int, face_index: int) -> ImageFont.ImageFont:
    if not path_str:
        return ImageFont.load_default()
    try:
        return ImageFont.truetype(path_str, size=size, index=face_index)
    except Exception:
        try:
            return ImageFont.truetype(path_str, size=size)
        except Exception:
            return ImageFont.load_default()


def _load_ft_face(path: Path, face_index: int):
    if not HAS_FREETYPE:
        return None
    return freetype.Face(str(path), index=face_index)


# ========== 核心文字渲染引擎 ==========

class TextRenderer:
    """
    独立文字渲染器：
    - 所有输出均为原生像素级 1-bit Mask（PIL mode="1"：非零=前景墨水像素，0=透明背景）
    - 支持 5 种渲染模式：legacy / pillow_mono / freetype_mono / supersample / bitmap
    """

    def __init__(self, registry: Optional[FontRegistry] = None) -> None:
        self.registry = registry or FontRegistry()
        self._ft_face_cache: Dict[Tuple[Any, ...], Tuple[List[Tuple[Any, FontSpec, Optional[int], int]], int]] = {}
        self._warned_bitmap_fallbacks: set[Tuple[str, int]] = set()

    def resolve_style_fonts(self, style: TextStyle) -> Tuple[Optional[FontSpec], List[FontSpec]]:
        st = style.normalized()
        prefer_bitmap = st.mode == "bitmap"
        eff_face_index = st.face_index
        if st.mode == "legacy" and eff_face_index is None and st.font is not None:
            # 保持 legacy 基线与旧版 ImageFont.truetype(path, size) 默认 index=0 逐像素一致
            if str(st.font) not in self.registry._specs:
                eff_face_index = 0
        primary = self.registry.resolve(st.font, face_index=eff_face_index, prefer_bitmap=prefer_bitmap)

        # 若未指定字体，尝试自动选择合适字体
        if primary is None:
            if prefer_bitmap:
                for sp in self.registry.list_fonts():
                    if sp.is_bitmap:
                        primary = sp
                        break
            if primary is None:
                for k in ("lxgw_wenkai_screen", "lxgw_wenkai_regular", "noto_sans_sc_regular", "wqy_zenhei_regular"):
                    sp = self.registry.get(k)
                    if sp is not None:
                        primary = sp
                        break
            if primary is None and self.registry.list_fonts():
                primary = self.registry.list_fonts()[0]

        fallbacks: List[FontSpec] = []
        seen = {(primary.path, primary.face_index)} if primary else set()
        for fb_ref in st.fallback_fonts:
            sp = self.registry.resolve(fb_ref, prefer_bitmap=prefer_bitmap)
            if sp and (sp.path, sp.face_index) not in seen:
                fallbacks.append(sp)
                seen.add((sp.path, sp.face_index))
        for sp in self.registry.default_fallback_chain(primary):
            if (sp.path, sp.face_index) not in seen:
                fallbacks.append(sp)
                seen.add((sp.path, sp.face_index))

        return primary, fallbacks

    @staticmethod
    def select_bitmap_strike(
        spec: Optional[FontSpec],
        target_size: int,
        face=None,
    ) -> Tuple[Optional[int], Optional[int], int]:
        """
        为点阵字体计算最佳原生字号与整数缩放倍率。
        返回: (strike_index_or_None, native_ppem_or_None, int_scale)
        - 优先精确 1x 匹配；其次选取最大可整除 target_size 的原生字号（仅允许整数倍 >=2）。
        - 若无整数倍匹配，返回 (None, None, 0)。
        """
        available: List[Tuple[Optional[int], int]] = []
        if face is not None:
            for idx, sz in enumerate(getattr(face, "available_sizes", [])):
                ppem = int(sz.y_ppem >> 6) if (sz.y_ppem >> 6) > 0 else int(sz.height)
                if ppem > 0:
                    available.append((idx, ppem))
        if not available and spec is not None and spec.native_sizes:
            for ppem in spec.native_sizes:
                if ppem > 0:
                    available.append((None, int(ppem)))

        if not available:
            return None, None, 0

        # 1) 精确原生 1x 匹配
        for idx, ppem in available:
            if ppem == target_size:
                return idx, ppem, 1

        # 2) 最大整数倍匹配（如 16 -> 32, 14 -> 28, 13 -> 26, 12 -> 24）
        divisors = [(idx, ppem, target_size // ppem) for idx, ppem in available if target_size > ppem and target_size % ppem == 0]
        if divisors:
            divisors.sort(key=lambda t: t[1], reverse=True)
            return divisors[0]

        return None, None, 0

    def is_size_supported_for_bitmap(self, style: TextStyle) -> bool:
        st = style.normalized()
        primary, _ = self.resolve_style_fonts(st)
        if primary is None:
            return False
        face = _load_ft_face(primary.path, primary.face_index) if HAS_FREETYPE else None
        _, native_ppem, scale = self.select_bitmap_strike(primary, st.size, face=face)
        return native_ppem is not None and scale >= 1

    def measure_text(self, text: str, style: TextStyle) -> float:
        """使用与目标渲染后端一致的度量逻辑计算单行像素宽度，防止换行错位或裁切。"""
        if not text:
            return 0.0
        st = style.normalized()

        if st.mode == "freetype_mono" and HAS_FREETYPE:
            return float(self._measure_freetype(text, st, bitmap_mode=False))

        if st.mode == "bitmap":
            if HAS_FREETYPE:
                return float(self._measure_freetype(text, st, bitmap_mode=True))
            return float(self._measure_pillow(text, st))

        return float(self._measure_pillow(text, st))

    def _measure_pillow(self, text: str, st: TextStyle) -> float:
        primary, _ = self.resolve_style_fonts(st)
        font = _load_pil_font_cached(str(primary.path) if primary else "", st.size, primary.face_index if primary else 0)
        dummy = ImageDraw.Draw(Image.new("L", (1, 1), 255))
        if st.letter_spacing == 0:
            return float(dummy.textlength(text, font=font))
        total = 0.0
        for i, ch in enumerate(text):
            total += float(dummy.textlength(ch, font=font))
            if i + 1 < len(text):
                total += st.letter_spacing
        return total

    def _prepare_ft_faces(
        self,
        st: TextStyle,
        bitmap_mode: bool,
    ) -> Tuple[List[Tuple[Any, FontSpec, Optional[int], int]], int]:
        """加载主字体与回退链的 FreeType Face，返回 ([(face, spec, strike_idx, int_scale)...], baseline_offset_px)。"""
        cache_key = (
            str(st.font) if st.font is not None else "",
            st.face_index,
            st.size,
            bitmap_mode,
            st.strict_bitmap_size,
            st.fallback_fonts,
        )
        cached = self._ft_face_cache.get(cache_key)
        if cached is not None:
            return cached

        primary, fallbacks = self.resolve_style_fonts(st)
        ordered = ([primary] if primary else []) + fallbacks
        prepared: List[Tuple[Any, FontSpec, Optional[int], int]] = []

        for idx_in_chain, sp in enumerate(ordered):
            try:
                face = _load_ft_face(sp.path, sp.face_index)
                if face is None:
                    continue
                if bitmap_mode and idx_in_chain == 0:
                    strike_idx, native_ppem, int_scale = self.select_bitmap_strike(sp, st.size, face=face)
                    if native_ppem is None or int_scale < 1:
                        if st.strict_bitmap_size:
                            raise UnsupportedBitmapSizeError(
                                f"点阵字体 {sp.family} 不支持非整数倍字号 {st.size}px（原生字号: {list(sp.native_sizes)}）"
                            )
                        # 非严格模式：不进行非整数倍拉伸，安全回退至 FreeType MONO 渲染
                        warn_key = (sp.family, st.size)
                        if warn_key not in self._warned_bitmap_fallbacks:
                            self._warned_bitmap_fallbacks.add(warn_key)
                            logger.warning(
                                "点阵字体 %s 不支持 %dpx 的整数倍缩放，安全回退至 FreeType MONO 渲染",
                                sp.family,
                                st.size,
                            )
                        face.set_pixel_sizes(0, st.size)
                        prepared.append((face, sp, None, 1))
                        continue
                    if strike_idx is not None:
                        face.select_size(strike_idx)
                    else:
                        face.set_pixel_sizes(0, native_ppem)
                    prepared.append((face, sp, strike_idx, int_scale))
                else:
                    # 回退字体或普通 freetype_mono
                    if bitmap_mode and sp.is_bitmap:
                        s_idx, n_ppem, i_scale = self.select_bitmap_strike(sp, st.size, face=face)
                        if n_ppem is not None and i_scale >= 1:
                            if s_idx is not None:
                                face.select_size(s_idx)
                            else:
                                face.set_pixel_sizes(0, n_ppem)
                            prepared.append((face, sp, s_idx, i_scale))
                            continue
                    if getattr(face, "is_scalable", True):
                        face.set_pixel_sizes(0, st.size)
                        prepared.append((face, sp, None, 1))
                    elif getattr(face, "available_sizes", None):
                        s_idx, n_ppem, i_scale = self.select_bitmap_strike(sp, st.size, face=face)
                        if s_idx is not None and i_scale >= 1:
                            face.select_size(s_idx)
                            prepared.append((face, sp, s_idx, i_scale))
            except UnsupportedBitmapSizeError:
                raise
            except Exception as exc:
                logger.debug("加载 FreeType 字体失败 %s: %s", sp.path, exc)

        baseline_offset = int(round(st.size * 0.82))
        if prepared:
            f0, _, _, scale0 = prepared[0]
            asc_px = int(round((f0.size.ascender / 64.0) * scale0))
            if asc_px > 0:
                baseline_offset = asc_px
        result = (prepared, baseline_offset)
        self._ft_face_cache[cache_key] = result
        return result

    def _measure_freetype(self, text: str, st: TextStyle, bitmap_mode: bool) -> int:
        prepared, _ = self._prepare_ft_faces(st, bitmap_mode=bitmap_mode)
        if not prepared:
            return int(round(self._measure_pillow(text, st)))

        load_flags = freetype.FT_LOAD_TARGET_MONO
        pen_x = 0
        prev_face = None
        prev_gidx = 0
        for i, ch in enumerate(text):
            chosen = self._pick_face_for_char(prepared, ch)
            if chosen is None:
                continue
            face, _, _, scale, gidx = chosen
            if prev_face is face and getattr(face, "has_kerning", False) and prev_gidx and gidx:
                try:
                    kern = face.get_kerning(prev_gidx, gidx)
                    pen_x += int(round((kern.x / 64.0) * scale))
                except Exception:
                    pass
            face.load_glyph(gidx, load_flags)
            adv = max(0, int(round((face.glyph.advance.x / 64.0) * scale)))
            pen_x += adv
            if i + 1 < len(text):
                pen_x += st.letter_spacing
            prev_face = face
            prev_gidx = gidx
        return pen_x

    @staticmethod
    def _pick_face_for_char(
        prepared: List[Tuple[Any, FontSpec, Optional[int], int]],
        ch: str,
    ) -> Optional[Tuple[Any, FontSpec, Optional[int], int, int]]:
        cp = ord(ch)
        for face, sp, s_idx, scale in prepared:
            gidx = face.get_char_index(cp)
            if gidx != 0:
                return face, sp, s_idx, scale, gidx
        if prepared:
            face, sp, s_idx, scale = prepared[0]
            return face, sp, s_idx, scale, 0
        return None

    def wrap_text(
        self,
        text: str,
        style: TextStyle,
        max_width: int,
        max_lines: int,
    ) -> List[str]:
        """中文/中英混排自动折行；legacy 模式保持原逻辑，V2 模式附加避首标点优化。"""
        if not text or max_lines <= 0:
            return []
        st = style.normalized()
        lines: List[str] = []
        line = ""

        for ch in text:
            if ch in ("\r", "\n"):
                if line:
                    lines.append(line)
                    line = ""
                    if len(lines) >= max_lines:
                        break
                continue

            test = line + ch
            if self.measure_text(test, st) <= max_width:
                line = test
            else:
                if st.mode != "legacy" and ch in _NO_START_PUNCT and line:
                    # 避首标点：若当前行略超宽且非最后一行，把行尾 1 个字推到下一行与标点同行
                    if len(line) >= 2 and len(lines) + 1 < max_lines:
                        carried = line[-1] + ch
                        lines.append(line[:-1])
                        line = carried
                        continue
                if line:
                    lines.append(line)
                line = ch
                if len(lines) >= max_lines:
                    break

        if line and len(lines) < max_lines:
            lines.append(line)
        return lines

    def render_text_mask(
        self,
        canvas_size: Tuple[int, int],
        runs: Sequence[Tuple[int, int, str, TextStyle]],
        *,
        divider_y: Optional[int] = None,
    ) -> Image.Image:
        """
        将多段文字渲染到一张原生分辨率 1-bit Mask（mode="1"）：
        - 像素值 255(1) = 前景文字墨水，0 = 背景透明。
        - 支持同一栏内不同语义角色采用不同字体、字号与渲染模式。
        """
        w, h = int(canvas_size[0]), int(canvas_size[1])
        mask = Image.new("1", (w, h), 0)

        if divider_y is not None and 0 <= divider_y < h:
            d = ImageDraw.Draw(mask)
            d.line([(0, divider_y), (w - 1, divider_y)], fill=1, width=1)

        for x, y, text, raw_style in runs:
            if not text:
                continue
            st = raw_style.normalized()
            sub = self._render_single_run_mask((w, h), int(x), int(y), text, st)
            # 按位 OR 合并到总 1-bit mask（不改变已有像素，绝无二次量化）
            mask.paste(1, (0, 0), sub)

        return mask

    def _render_single_run_mask(
        self,
        canvas_size: Tuple[int, int],
        x: int,
        y: int,
        text: str,
        st: TextStyle,
    ) -> Image.Image:
        if st.mode == "legacy":
            return self._render_legacy_mask(canvas_size, x, y, text, st)
        if st.mode == "pillow_mono":
            return self._render_pillow_mono_mask(canvas_size, x, y, text, st)
        if st.mode == "freetype_mono":
            if HAS_FREETYPE:
                return self._render_freetype_mask(canvas_size, x, y, text, st, bitmap_mode=False)
            logger.warning("未安装 freetype-py，freetype_mono 自动降级为 pillow_mono")
            return self._render_pillow_mono_mask(canvas_size, x, y, text, st)
        if st.mode == "supersample":
            return self._render_supersample_mask(canvas_size, x, y, text, st)
        if st.mode == "bitmap":
            if HAS_FREETYPE:
                return self._render_freetype_mask(canvas_size, x, y, text, st, bitmap_mode=True)
            logger.warning("未安装 freetype-py，bitmap 模式降级为 pillow_mono")
            return self._render_pillow_mono_mask(canvas_size, x, y, text, st)
        return self._render_legacy_mask(canvas_size, x, y, text, st)

    def _draw_pil_text_with_spacing(
        self,
        draw: ImageDraw.ImageDraw,
        x: int,
        y: int,
        text: str,
        font: ImageFont.ImageFont,
        fill: int,
        letter_spacing: int,
    ) -> None:
        if letter_spacing == 0:
            draw.text((x, y), text, font=font, fill=fill)
            return
        cur_x = float(x)
        for ch in text:
            draw.text((int(round(cur_x)), y), ch, font=font, fill=fill)
            cur_x += float(draw.textlength(ch, font=font)) + letter_spacing

    def _render_legacy_mask(
        self,
        canvas_size: Tuple[int, int],
        x: int,
        y: int,
        text: str,
        st: TextStyle,
    ) -> Image.Image:
        """与旧版 _render_text_bar_l + lut=[0 if v < threshold else 1] 逐像素等价。"""
        primary, _ = self.resolve_style_fonts(st)
        font = _load_pil_font_cached(str(primary.path) if primary else "", st.size, primary.face_index if primary else 0)
        gray = Image.new("L", canvas_size, 255)
        draw = ImageDraw.Draw(gray)
        self._draw_pil_text_with_spacing(draw, x, y, text, font, fill=0, letter_spacing=st.letter_spacing)
        lut = [255 if v < st.threshold else 0 for v in range(256)]
        return gray.point(lut, mode="1")

    def _render_pillow_mono_mask(
        self,
        canvas_size: Tuple[int, int],
        x: int,
        y: int,
        text: str,
        st: TextStyle,
    ) -> Image.Image:
        """Pillow 原生 1-bit 单色模式（fontmode='1'），不经过灰度硬阈值截断。"""
        primary, _ = self.resolve_style_fonts(st)
        font = _load_pil_font_cached(str(primary.path) if primary else "", st.size, primary.face_index if primary else 0)
        mask = Image.new("1", canvas_size, 0)
        draw = ImageDraw.Draw(mask)
        draw.fontmode = "1"
        self._draw_pil_text_with_spacing(draw, x, y, text, font, fill=1, letter_spacing=st.letter_spacing)
        return mask

    def _render_supersample_mask(
        self,
        canvas_size: Tuple[int, int],
        x: int,
        y: int,
        text: str,
        st: TextStyle,
    ) -> Image.Image:
        """
        2x / 4x / 8x 超采样 -> BOX 精确面积平均下采样 -> 像素覆盖率二值化为原生 1-bit Mask。
        """
        scale = st.supersample_scale
        w, h = canvas_size
        hi_w, hi_h = w * scale, h * scale

        primary, _ = self.resolve_style_fonts(st)
        hi_font = _load_pil_font_cached(
            str(primary.path) if primary else "",
            st.size * scale,
            primary.face_index if primary else 0,
        )
        hi_gray = Image.new("L", (hi_w, hi_h), 255)
        hi_draw = ImageDraw.Draw(hi_gray)
        self._draw_pil_text_with_spacing(
            hi_draw,
            x * scale,
            y * scale,
            text,
            hi_font,
            fill=0,
            letter_spacing=st.letter_spacing * scale,
        )
        # BOX 滤波器对整数倍 scale×scale 块执行精确算术平均（面积覆盖率）
        down_gray = hi_gray.resize((w, h), Image.Resampling.BOX)
        lut = [255 if v < st.threshold else 0 for v in range(256)]
        return down_gray.point(lut, mode="1")

    def _render_freetype_mask(
        self,
        canvas_size: Tuple[int, int],
        x: int,
        y: int,
        text: str,
        st: TextStyle,
        *,
        bitmap_mode: bool,
    ) -> Image.Image:
        """
        FreeType 原生 MONO Hinting / 点阵 strike 栅格化：
        - 严格使用 FT_LOAD_RENDER | FT_LOAD_TARGET_MONO（无全局膨胀）
        - 精确处理 ascender baseline、bitmap_left / bitmap_top、advance.x >> 6、
          kerning、pitch 正负方向、MSB-first 1-bit 解包与逐字字体回退。
        """
        w, h = canvas_size
        prepared, baseline_offset = self._prepare_ft_faces(st, bitmap_mode=bitmap_mode)
        if not prepared:
            return self._render_pillow_mono_mask(canvas_size, x, y, text, st)

        mask = Image.new("1", (w, h), 0)
        pixels = mask.load()

        load_flags = freetype.FT_LOAD_RENDER | freetype.FT_LOAD_TARGET_MONO
        pen_x = int(x)
        baseline_y = int(y) + baseline_offset
        prev_face = None
        prev_gidx = 0

        for i, ch in enumerate(text):
            chosen = self._pick_face_for_char(prepared, ch)
            if chosen is None:
                continue
            face, _, _, scale, gidx = chosen

            if prev_face is face and getattr(face, "has_kerning", False) and prev_gidx and gidx:
                try:
                    kern = face.get_kerning(prev_gidx, gidx)
                    pen_x += int(round((kern.x / 64.0) * scale))
                except Exception:
                    pass

            face.load_glyph(gidx, load_flags)
            slot = face.glyph
            bmp = slot.bitmap

            gx = pen_x + int(slot.bitmap_left) * scale
            gy = baseline_y - int(slot.bitmap_top) * scale

            rows = int(bmp.rows)
            cols = int(bmp.width)
            pitch = int(bmp.pitch)
            abs_pitch = abs(pitch)
            buf = bmp.buffer
            pixel_mode = int(bmp.pixel_mode)

            if rows > 0 and cols > 0 and abs_pitch > 0 and buf:
                for r in range(rows):
                    src_row = r if pitch >= 0 else (rows - 1 - r)
                    row_off = src_row * abs_pitch
                    for c in range(cols):
                        if pixel_mode == freetype.FT_PIXEL_MODE_MONO:
                            byte_val = buf[row_off + (c >> 3)]
                            lit = (byte_val & (0x80 >> (c & 7))) != 0
                        else:
                            # 极少数特殊字形若返回灰度位图，按中值 128 判定，不膨胀
                            lit = buf[row_off + c] >= 128
                        if not lit:
                            continue
                        if scale == 1:
                            px = gx + c
                            py = gy + r
                            if 0 <= px < w and 0 <= py < h:
                                pixels[px, py] = 255
                        else:
                            # 严格整数倍最近邻像素块扩展
                            py0 = gy + r * scale
                            px0 = gx + c * scale
                            for dy in range(scale):
                                py = py0 + dy
                                if 0 <= py < h:
                                    for dx in range(scale):
                                        px = px0 + dx
                                        if 0 <= px < w:
                                            pixels[px, py] = 255

            adv = max(0, int(round((slot.advance.x / 64.0) * scale)))
            pen_x += adv
            if i + 1 < len(text):
                pen_x += st.letter_spacing
            prev_face = face
            prev_gidx = gidx

        return mask


# ========== 原生调色板 1-bit Mask 合成 ==========

def composite_text_mask(
    canvas_p: Image.Image,
    mask_1bit: Image.Image,
    origin: Tuple[int, int] = (0, 0),
    *,
    fg_index: int = 0,
    bg_index: int = 1,
    fill_bg: bool = True,
) -> Image.Image:
    """
    将 1-bit 文字图层直接合成到已完成六色量化的 E6 索引画布（mode="P"）：
    - 严格校验 fg_index / bg_index 位于 0..5（E6 六色合法逻辑索引）
    - 禁止二次缩放、抖动或量化
    """
    if canvas_p.mode != "P":
        raise ValueError(f"canvas_p 必须为 mode='P'，当前为 {canvas_p.mode}")
    if fg_index not in VALID_E6_LOGICAL_INDICES:
        raise ValueError(f"非法 E6 前景色索引: {fg_index}")
    if bg_index not in VALID_E6_LOGICAL_INDICES:
        raise ValueError(f"非法 E6 背景色索引: {bg_index}")

    mask = mask_1bit if mask_1bit.mode == "1" else mask_1bit.convert("1")
    ox, oy = int(origin[0]), int(origin[1])
    mw, mh = mask.size

    if fill_bg:
        canvas_p.paste(int(bg_index), (ox, oy, ox + mw, oy + mh))

    canvas_p.paste(int(fg_index), (ox, oy), mask)
    return canvas_p


def render_text_bar_layers(
    *,
    side_text: str,
    date_display: str,
    loc_display: str,
    width: int,
    height: int,
    orientation: str,
    typography: TypographyConfig,
    renderer: Optional[TextRenderer] = None,
) -> List[Tuple[Image.Image, int]]:
    """
    按语义角色排布底部文字栏，返回 [(mask_1bit, fg_color_index), ...]。
    - 若全栏使用同一前景色（默认 0=黑），返回单张合并后的 1-bit Mask，减少合成开销；
    - 若不同语义角色指定不同 E6 颜色（如红/蓝日期），分别输出独立 1-bit Mask 按序合成。
    """
    tr = renderer or TextRenderer()
    padding_x = 24
    text_width = width - 2 * padding_x
    side_clean = (side_text or "").strip()

    runs: List[Tuple[int, int, str, TextStyle]] = []

    if orientation == "landscape":
        extra_h = max(0, height - 84)
        style_cap_lg = typography.style_for("caption_single")
        lines = tr.wrap_text(side_clean, style_cap_lg, text_width, max_lines=2)
        if len(lines) <= 1:
            style_date = typography.style_for("meta_date", compact=False)
            style_loc = typography.style_for("meta_location", compact=False)
            if lines:
                runs.append((padding_x, 12, lines[0], style_cap_lg))
            meta_y = 50 + extra_h
        else:
            style_cap_sm = typography.style_for("caption_multi")
            style_date = typography.style_for("meta_date", compact=True)
            style_loc = typography.style_for("meta_location", compact=True)
            lines = tr.wrap_text(side_clean, style_cap_sm, text_width, max_lines=2)
            y = 7
            step = style_cap_sm.line_height or 22
            for line in lines:
                runs.append((padding_x, y, line, style_cap_sm))
                y += step
            meta_y = 56 + extra_h
    else:
        extra_h = max(0, height - 100)
        style_cap = typography.style_for("portrait_caption")
        style_date = typography.style_for("portrait_meta")
        style_loc = typography.style_for("portrait_meta")
        y = 10
        step = style_cap.line_height or 25
        if side_clean:
            lines = tr.wrap_text(side_clean, style_cap, text_width, max_lines=2)
            for line in lines:
                runs.append((padding_x, y, line, style_cap))
                y += step
        meta_y = 66 + extra_h

    if date_display:
        runs.append((padding_x, meta_y, date_display, style_date))

    if loc_display:
        loc_w = tr.measure_text(loc_display, style_loc)
        loc_x = max(padding_x, int(round(padding_x + text_width - loc_w)))
        runs.append((loc_x, meta_y, loc_display, style_loc))

    # 按 E6 前景色分组生成 1-bit Mask（保留分隔线在 divider_color_index 层）
    by_color: Dict[int, List[Tuple[int, int, str, TextStyle]]] = {}
    div_color = int(typography.divider_color_index)
    by_color.setdefault(div_color, [])
    for run in runs:
        fg = int(run[3].color_index)
        by_color.setdefault(fg, []).append(run)

    layers: List[Tuple[Image.Image, int]] = []
    for fg_idx, color_runs in by_color.items():
        div_y = 0 if fg_idx == div_color else None
        mask = tr.render_text_mask((width, height), color_runs, divider_y=div_y)
        layers.append((mask, fg_idx))
    return layers


# ========== 产品化 Web 配置层（浅显易懂选项 + 持久化 + 实时预览） ==========

UI_STYLE_PRESETS: Tuple[Dict[str, Any], ...] = (
    {
        "id": "legacy",
        "label": "经典默认",
        "desc": "沿用原版渲染方式，随时可一键回退",
        "mode": "legacy",
        "supports_weight": True,
        "default_weight": "bold",
    },
    {
        "id": "sharp_mono",
        "label": "锐利清晰（推荐试看）",
        "desc": "像素网格对齐，消除肥边与不规则锯齿，横竖笔画干净利落",
        "mode": "freetype_mono",
        "supports_weight": False,
        "default_weight": "standard",
    },
    {
        "id": "balanced_hd",
        "label": "高精均衡",
        "desc": "4 倍超精细采样后取平均，笔画粗细过渡均匀，可自由调深浅",
        "mode": "supersample",
        "supersample_scale": 4,
        "supports_weight": True,
        "default_weight": "standard",
    },
    {
        "id": "slim_mono",
        "label": "极简纤细",
        "desc": "轻量单色直出，轮廓清爽偏细",
        "mode": "pillow_mono",
        "supports_weight": False,
        "default_weight": "standard",
    },
    {
        "id": "retro_pixel",
        "label": "复古像素点阵",
        "desc": "使用原生像素点阵字体（自动匹配清晰整数像素字号）",
        "mode": "bitmap",
        "supports_weight": False,
        "default_weight": "standard",
    },
)

UI_WEIGHT_LEVELS: Tuple[Dict[str, Any], ...] = (
    {"id": "light", "label": "偏细清爽", "threshold": 110},
    {"id": "standard", "label": "标准适中", "threshold": 128},
    {"id": "medium", "label": "微粗醒目", "threshold": 145},
    {"id": "bold", "label": "浓郁加粗（旧默认）", "threshold": 165},
    {"id": "heavy", "label": "极浓厚重", "threshold": 185},
)

UI_SIZE_PRESETS: Tuple[Dict[str, Any], ...] = (
    {
        "id": "compact",
        "label": "紧凑小号",
        "desc": "正文 20px / 日期 16px，留白更宽裕",
        "landscape_bar_height": 84,
        "portrait_bar_height": 100,
        "caption_single": 20,
        "caption_multi": 18,
        "caption_multi_lh": 21,
        "meta": 16,
        "meta_compact": 15,
        "portrait_caption": 20,
        "portrait_meta": 18,
    },
    {
        "id": "standard",
        "label": "标准适中（默认）",
        "desc": "正文 22px / 日期 18px，与原版比例一致",
        "landscape_bar_height": 84,
        "portrait_bar_height": 100,
        "caption_single": 22,
        "caption_multi": 19,
        "caption_multi_lh": 22,
        "meta": 18,
        "meta_compact": 16,
        "portrait_caption": 22,
        "portrait_meta": 20,
    },
    {
        "id": "large",
        "label": "大字清晰",
        "desc": "正文 25px / 日期 19px，文字栏稍增高，远看更轻松",
        "landscape_bar_height": 94,
        "portrait_bar_height": 108,
        "caption_single": 25,
        "caption_multi": 21,
        "caption_multi_lh": 24,
        "meta": 19,
        "meta_compact": 17,
        "portrait_caption": 24,
        "portrait_meta": 21,
    },
)

UI_DATE_COLORS: Tuple[Dict[str, Any], ...] = (
    {"id": "black", "label": "经典纯黑", "color_index": 0},
    {"id": "red", "label": "墨水屏红", "color_index": 3},
    {"id": "blue", "label": "墨水屏蓝", "color_index": 4},
    {"id": "green", "label": "墨水屏绿", "color_index": 5},
)

_FRIENDLY_FONT_NAMES: Dict[str, str] = {
    "lxgw_wenkai_screen": "霞鹜文楷 · 墨水屏优化版",
    "lxgw_wenkai_regular": "霞鹜文楷 · 常规体",
    "lxgw_wenkai_medium": "霞鹜文楷 · 中粗体",
    "noto_sans_sc_regular": "思源黑体 · 常规",
    "noto_sans_sc_medium": "思源黑体 · 中粗",
    "noto_sans_sc_bold": "思源黑体 · 粗体",
    "noto_serif_sc_regular": "思源宋体 · 常规",
    "noto_serif_sc_bold": "思源宋体 · 粗体",
    "wqy_zenhei_sharp": "文泉驿点阵正黑（原生点阵）",
    "wqy_zenhei_regular": "文泉驿正黑 · 常规",
    "chillbitmap_16px": "寒蝉点阵体（16px 像素风）",
    "unifont_16px": "Unifont（16px 像素风）",
}

DEFAULT_UI_TYPOGRAPHY_SETTINGS: Dict[str, Any] = {
    "style_preset": "legacy",
    "weight_level": "bold",
    "size_preset": "standard",
    "caption_font": "auto",
    "meta_font": "same",
    "date_color": "black",
}


def friendly_font_label(spec: FontSpec) -> str:
    if spec.key in _FRIENDLY_FONT_NAMES:
        return _FRIENDLY_FONT_NAMES[spec.key]
    suffix = "（点阵）" if spec.is_bitmap else (f" · {spec.weight}" if spec.weight else "")
    return f"{spec.family}{suffix}"


def list_friendly_fonts(registry: FontRegistry) -> List[Dict[str, Any]]:
    """过滤杂乱的多语言重复子面，仅向 Web 页面展示面向中文用户的清晰字体选项。"""
    items: List[Dict[str, Any]] = []
    seen_keys: set[str] = set()
    # 过滤非简体子面（JP/KR/TC/HK/Mono），保留所有简体中文、用户自定义 /data/fonts 字体与点阵字体
    skip_tokens = ("_jp_", "_kr_", "_tc_", "_hk_", "mono_cjk", "wqy_zenhei_mono")
    for sp in registry.list_fonts():
        if sp.key in seen_keys:
            continue
        is_user_font = any(str(sp.path).startswith(str(d)) for d in registry.search_dirs[:3])
        if not is_user_font and any(tok in sp.key for tok in skip_tokens):
            continue
        seen_keys.add(sp.key)
        items.append(
            {
                "key": sp.key,
                "label": friendly_font_label(sp),
                "is_bitmap": sp.is_bitmap,
                "native_sizes": list(sp.native_sizes),
                "path": str(sp.path),
            }
        )
    return items


def normalize_ui_typography_settings(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    valid_styles = {p["id"] for p in UI_STYLE_PRESETS}
    valid_weights = {w["id"] for w in UI_WEIGHT_LEVELS}
    valid_sizes = {s["id"] for s in UI_SIZE_PRESETS}
    valid_colors = {c["id"] for c in UI_DATE_COLORS}

    style_id = str(data.get("style_preset", DEFAULT_UI_TYPOGRAPHY_SETTINGS["style_preset"]) or "legacy").strip()
    if style_id not in valid_styles:
        style_id = "legacy"

    weight_id = str(data.get("weight_level", DEFAULT_UI_TYPOGRAPHY_SETTINGS["weight_level"]) or "standard").strip()
    if weight_id not in valid_weights:
        weight_id = "bold" if style_id == "legacy" else "standard"

    size_id = str(data.get("size_preset", DEFAULT_UI_TYPOGRAPHY_SETTINGS["size_preset"]) or "standard").strip()
    if size_id not in valid_sizes:
        size_id = "standard"

    date_color = str(data.get("date_color", DEFAULT_UI_TYPOGRAPHY_SETTINGS["date_color"]) or "black").strip()
    if date_color not in valid_colors:
        date_color = "black"

    caption_font = str(data.get("caption_font", "auto") or "auto").strip()
    meta_font = str(data.get("meta_font", "same") or "same").strip()

    return {
        "style_preset": style_id,
        "weight_level": weight_id,
        "size_preset": size_id,
        "caption_font": caption_font,
        "meta_font": meta_font,
        "date_color": date_color,
    }


def build_typography_from_ui_settings(
    ui_settings: Dict[str, Any],
    *,
    default_font: Optional[Path] = None,
    registry: Optional[FontRegistry] = None,
) -> TypographyConfig:
    """将浅显的 Web 配置翻译为底层 TypographyConfig。"""
    s = normalize_ui_typography_settings(ui_settings)
    preset = next(p for p in UI_STYLE_PRESETS if p["id"] == s["style_preset"])
    weight = next(w for w in UI_WEIGHT_LEVELS if w["id"] == s["weight_level"])
    sz = next(x for x in UI_SIZE_PRESETS if x["id"] == s["size_preset"])
    dcol = next(c for c in UI_DATE_COLORS if c["id"] == s["date_color"])

    mode = str(preset["mode"])
    ss_scale = int(preset.get("supersample_scale", 4))
    threshold = int(weight["threshold"])

    # 解析正文与日期/地点字体
    cap_font_ref: Optional[str | Path] = None if s["caption_font"] in ("auto", "") else s["caption_font"]
    if s["meta_font"] in ("same", ""):
        meta_font_ref = cap_font_ref
    elif s["meta_font"] == "auto":
        meta_font_ref = None
    else:
        meta_font_ref = s["meta_font"]

    # 复古像素点阵预设：若用户没手动选点阵字体，自动优先挑已安装的点阵体，并把字号对齐到 16px / 24px
    cap_mode = mode
    meta_mode = mode
    cap_single_sz = int(sz["caption_single"])
    cap_multi_sz = int(sz["caption_multi"])
    meta_sz = int(sz["meta"])
    meta_compact_sz = int(sz["meta_compact"])

    if mode == "bitmap":
        reg = registry or FontRegistry()
        bmp = next((f for f in reg.list_fonts() if f.is_bitmap), None)
        if cap_font_ref is None and bmp is not None:
            cap_font_ref = bmp.key
        if meta_font_ref is None and bmp is not None:
            meta_font_ref = bmp.key
        # 点阵模式下自动使用原生整数像素字号，避免拉伸畸变
        if s["size_preset"] == "large":
            cap_single_sz, cap_multi_sz, meta_sz, meta_compact_sz = 24, 16, 16, 16
        else:
            cap_single_sz, cap_multi_sz, meta_sz, meta_compact_sz = 16, 16, 16, 16
    else:
        # 若用户在非点阵模式下单独把日期/地点选成了点阵字体，自动为日期/地点启用 bitmap 16px
        if meta_font_ref and registry is not None:
            meta_sp = registry.resolve(meta_font_ref, prefer_bitmap=True)
            if meta_sp and meta_sp.is_bitmap:
                meta_mode = "bitmap"
                meta_sz = 16
                meta_compact_sz = 16

    roles: Dict[str, Any] = {
        "landscape_bar_height": int(sz["landscape_bar_height"]),
        "portrait_bar_height": int(sz["portrait_bar_height"]),
        "caption_single": {
            "font": cap_font_ref,
            "size": cap_single_sz,
            "line_height": cap_single_sz + 4,
            "mode": cap_mode,
            "threshold": threshold,
            "supersample_scale": ss_scale,
            "color_index": 0,
        },
        "caption_multi": {
            "font": cap_font_ref,
            "size": cap_multi_sz,
            "line_height": int(sz["caption_multi_lh"]),
            "mode": cap_mode,
            "threshold": threshold,
            "supersample_scale": ss_scale,
            "color_index": 0,
        },
        "meta_date": {
            "font": meta_font_ref,
            "size": meta_sz,
            "size_compact": meta_compact_sz,
            "line_height": meta_sz + 4,
            "mode": meta_mode,
            "threshold": threshold,
            "supersample_scale": ss_scale,
            "color_index": int(dcol["color_index"]),
        },
        "meta_location": {
            "font": meta_font_ref,
            "size": meta_sz,
            "size_compact": meta_compact_sz,
            "line_height": meta_sz + 4,
            "mode": meta_mode,
            "threshold": threshold,
            "supersample_scale": ss_scale,
            "color_index": 0,
        },
        "portrait_caption": {
            "font": cap_font_ref,
            "size": int(sz["portrait_caption"]) if cap_mode != "bitmap" else 16,
            "line_height": (int(sz["portrait_caption"]) + 3) if cap_mode != "bitmap" else 22,
            "mode": cap_mode,
            "threshold": threshold,
            "supersample_scale": ss_scale,
            "color_index": 0,
        },
        "portrait_meta": {
            "font": meta_font_ref,
            "size": int(sz["portrait_meta"]) if meta_mode != "bitmap" else 16,
            "line_height": (int(sz["portrait_meta"]) + 4) if meta_mode != "bitmap" else 20,
            "mode": meta_mode,
            "threshold": threshold,
            "supersample_scale": ss_scale,
            "color_index": int(dcol["color_index"]),
        },
    }
    return TypographyConfig.from_dict(
        roles,
        default_font=default_font,
        default_mode=mode,
        default_threshold=threshold,
        default_supersample_scale=ss_scale,
    )


def load_ui_typography_settings(settings_path: Path) -> Optional[Dict[str, Any]]:
    import json

    p = Path(settings_path)
    if not p.is_file():
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return normalize_ui_typography_settings(raw)
    except Exception as exc:
        logger.warning("读取文字样式配置失败 %s: %s", p, exc)
    return None


def save_ui_typography_settings(settings_path: Path, settings: Dict[str, Any]) -> Dict[str, Any]:
    import json
    import os

    clean = normalize_ui_typography_settings(settings)
    p = Path(settings_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)
    return clean

