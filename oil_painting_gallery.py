#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
InkTime 世界油画展与智能柔和构图装裱引擎（Oil Painting Gallery & Smart Framing）：
- 内置 21 幅经核验的 CC0 公有领域世界著名油画（芝加哥艺术博物馆 AIC + 纽约大都会博物馆 Met），
  涵盖印象派、后印象派、风景与自然、古典与现代经典四大流派，全部配有精选中文名、画家、年份与简短艺术导览。
- 支持联网按需拉取并永久缓存至 /data/paintings_cache/（拉取一次即可永久离线极速渲染），
  亦支持从 AIC 开放馆藏动态发现更多公有领域油画并调用 Gemini 免费通道生成中文简短导览。
- 油画专属 Spectra 6 六色显色优化：暗部细节提亮防死黑 + 笔触锐度增强 + 矿物质颜料饱和度平衡。
- 智能柔和构图装裱引擎（同时服务世界油画与个人照片，彻底告别生硬裁切）：
  - smart_mat（默认推荐）：比例接近（<=1.25 倍）时用显著性焦点裁切铺满；比例差异大时自动切换美术馆卡纸装裱完整呈现画作。
  - museum_mat：始终以美术馆温润卡纸 + 精致双线画框完整呈现 100% 原画。
  - smart_cover：始终铺满画面，通过边缘/色彩显著性与上三分之一人物构图权重自动找主体，不盲目中心硬切。
"""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import random
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import requests
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps


# ========== 产品化预设 ==========

UI_DISPLAY_SOURCES: Tuple[Dict[str, str], ...] = (
    {
        "id": "photos",
        "label": "我的个人相册",
        "desc": "每日从你的 Unraid 个人相册中精选回忆并配文上屏。",
    },
    {
        "id": "paintings",
        "label": "世界名画 · 油画展",
        "desc": "自动拉取芝加哥艺术博物馆 / 大都会博物馆公有领域油画，做 E6 油画显色优化并附底部简短中文导览。",
    },
    {
        "id": "mixed",
        "label": "相册 + 油画混播",
        "desc": "每日候选同时混入你的个人回忆与世界经典油画，轮播更有新鲜感。",
    },
)

UI_FRAMING_MODES: Tuple[Dict[str, str], ...] = (
    {
        "id": "portrait_contain",
        "label": "竖图原比例留空 / 横图智能铺满（推荐）",
        "desc": "所有竖版图片 100% 按原比例完整显示、两侧纯白留空绝不裁切；横版图片在横屏下智能找主体铺满。",
    },
    {
        "id": "contain",
        "label": "全部原比例完整显示（零裁切·纯白留空）",
        "desc": "无论横图还是竖图，一律 100% 按原比例完整显示且无画框占空间，多余区域留纯白，零裁切。",
    },
    {
        "id": "smart_mat",
        "label": "智能装裱（比例接近铺满 / 差异大加美术馆画框）",
        "desc": "横图比例接近时自动找主体铺满；竖图或比例差异大时自动加温润卡纸与双层细框完整展示。",
    },
    {
        "id": "museum_mat",
        "label": "美术馆卡纸画框（100% 完整画面 + 细框）",
        "desc": "无论原图比例如何，始终完整展示全部画面，四周配温润留白卡纸与双层细框线。",
    },
    {
        "id": "smart_cover",
        "label": "智能焦点铺满（始终全屏无白边）",
        "desc": "始终铺满整个显示区，通过边缘与色彩焦点算法自动居中主体裁切。",
    },
)

UI_PAINTING_GENRES: Tuple[Dict[str, str], ...] = (
    {"id": "all", "label": "全部流派（精选轮播）"},
    {"id": "impressionism", "label": "印象派光影（莫奈 / 雷诺阿 / 德加）"},
    {"id": "post_impressionism", "label": "后印象派与点彩（梵高 / 修拉）"},
    {"id": "landscape", "label": "风景与四季（干草堆 / 海滨 / 田园）"},
    {"id": "classical_modern", "label": "古典与现代经典（维米尔 / 霍珀 / 勃鲁盖尔）"},
)

VALID_DISPLAY_SOURCES = tuple(x["id"] for x in UI_DISPLAY_SOURCES)
VALID_FRAMING_MODES = tuple(dict.fromkeys(tuple(x["id"] for x in UI_FRAMING_MODES) + ("cover", "contain")))
VALID_PAINTING_GENRES = tuple(x["id"] for x in UI_PAINTING_GENRES)

MUSEUM_HEADERS = {
    "User-Agent": "InkTime-PhotoPainter/2.0 (Open-Source E-Ink Gallery Frame)",
    "Accept": "application/json, image/jpeg, */*",
}


# ========== 21 幅经核验的 CC0 公有领域世界油画馆藏清单 ==========

CURATED_OIL_PAINTINGS: Tuple[Dict[str, Any], ...] = (
    # --- 芝加哥艺术博物馆 (Art Institute of Chicago, CC0) ---
    {
        "id": "aic_27992",
        "source": "aic",
        "source_id": 27992,
        "image_id": "2d484387-2509-5e8e-2c43-22f9981972eb",
        "title_zh": "《大碗岛的星期天下午》",
        "artist_zh": "乔治·修拉",
        "year": "1884",
        "museum_zh": "芝加哥艺术博物馆",
        "genre": "post_impressionism",
        "preferred_orientation": "landscape",
        "description_zh": "数百万点彩原色在塞纳河畔交织出静谧午后，宛如天生为墨水屏点阵而生。",
    },
    {
        "id": "aic_28560",
        "source": "aic",
        "source_id": 28560,
        "image_id": "6644829f-f292-c5c4-a73c-0356a6fdbf0d",
        "title_zh": "《在阿尔勒的卧室》",
        "artist_zh": "文森特·梵高",
        "year": "1889",
        "museum_zh": "芝加哥艺术博物馆",
        "genre": "post_impressionism",
        "preferred_orientation": "landscape",
        "description_zh": "明黄木床、蔚蓝墙壁与朱红床单，是梵高在南法阳光下亲手搭建的安宁避风港。",
    },
    {
        "id": "aic_111628",
        "source": "aic",
        "source_id": 111628,
        "image_id": "831a05de-d3f6-f4fa-a460-23008dd58dda",
        "title_zh": "《夜鹰》",
        "artist_zh": "爱德华·霍珀",
        "year": "1942",
        "museum_zh": "芝加哥艺术博物馆",
        "genre": "classical_modern",
        "preferred_orientation": "landscape",
        "description_zh": "深夜街角灯火通明的小餐馆，将现代都市的孤独与静谧定格成永恒电影画面。",
    },
    {
        "id": "aic_20684",
        "source": "aic",
        "source_id": 20684,
        "image_id": "f8fd76e9-c396-5678-36ed-6a348c904d27",
        "title_zh": "《雨天的巴黎街道》",
        "artist_zh": "古斯塔夫·卡耶博特",
        "year": "1877",
        "museum_zh": "芝加哥艺术博物馆",
        "genre": "impressionism",
        "preferred_orientation": "landscape",
        "description_zh": "细雨打湿巴黎鹅卵石街道，撑伞行人擦肩而过，透视如摄影般清冽克制。",
    },
    {
        "id": "aic_14620",
        "source": "aic",
        "source_id": 14620,
        "image_id": "b0effb1c-ff23-bbaa-f809-9fd94e31c1a0",
        "title_zh": "《普维尔悬崖漫步》",
        "artist_zh": "克劳德·莫奈",
        "year": "1882",
        "museum_zh": "芝加哥艺术博物馆",
        "genre": "landscape",
        "preferred_orientation": "landscape",
        "description_zh": "诺曼底海风吹拂绿崖与白帆，轻快笔触让云影与裙摆一同在阳光里摇曳。",
    },
    {
        "id": "aic_64818",
        "source": "aic",
        "source_id": 64818,
        "image_id": "a38e2828-ec6f-ece1-a30f-70243449197b",
        "title_zh": "《夏末的干草堆》",
        "artist_zh": "克劳德·莫奈",
        "year": "1890",
        "museum_zh": "芝加哥艺术博物馆",
        "genre": "landscape",
        "preferred_orientation": "landscape",
        "description_zh": "莫奈在吉维尼田野追逐同一堆麦垛的光线流转，留住夏末最温柔的金色余晖。",
    },
    {
        "id": "aic_14624",
        "source": "aic",
        "source_id": 14624,
        "image_id": "4c364c64-2108-4e19-5fc5-1ab26ba924a7",
        "title_zh": "《秋日暮色干草堆》",
        "artist_zh": "克劳德·莫奈",
        "year": "1890",
        "museum_zh": "芝加哥艺术博物馆",
        "genre": "landscape",
        "preferred_orientation": "landscape",
        "description_zh": "夕阳把秋日草垛染成琥珀与靛紫，短暂天光在画布上化作浓烈诗意。",
    },
    {
        "id": "aic_81545",
        "source": "aic",
        "source_id": 81545,
        "image_id": "be0d3e50-a600-6f33-ea8f-16a34d892442",
        "title_zh": "《雪景落日干草堆》",
        "artist_zh": "克劳德·莫奈",
        "year": "1890",
        "museum_zh": "芝加哥艺术博物馆",
        "genre": "landscape",
        "preferred_orientation": "landscape",
        "description_zh": "冬日薄雪覆盖田野，落日橙红与雪地冷蓝碰撞出静谧而温暖的寒冬微光。",
    },
    {
        "id": "aic_16571",
        "source": "aic",
        "source_id": 16571,
        "image_id": "0f1cc0e0-e42e-be16-3f71-2022da38cb93",
        "title_zh": "《圣拉扎尔火车站》",
        "artist_zh": "克劳德·莫奈",
        "year": "1877",
        "museum_zh": "芝加哥艺术博物馆",
        "genre": "impressionism",
        "preferred_orientation": "landscape",
        "description_zh": "蒸汽与日光在玻璃铁架穹顶下升腾交融，工业时代也被莫奈画成了流动云海。",
    },
    {
        "id": "aic_16568",
        "source": "aic",
        "source_id": 16568,
        "image_id": "3c27b499-af56-f0d5-93b5-a7f2f1ad5813",
        "title_zh": "《睡莲》",
        "artist_zh": "克劳德·莫奈",
        "year": "1906",
        "museum_zh": "芝加哥艺术博物馆",
        "genre": "impressionism",
        "preferred_orientation": "landscape",
        "description_zh": "画面舍去地平线，只剩水面浮莲与倒映云影，如一首没有边界的蓝绿交响。",
    },
    {
        "id": "aic_14655",
        "source": "aic",
        "source_id": 14655,
        "image_id": "",
        "title_zh": "《露台上的两姐妹》",
        "artist_zh": "皮埃尔-奥古斯特·雷诺阿",
        "year": "1881",
        "museum_zh": "芝加哥艺术博物馆",
        "genre": "impressionism",
        "preferred_orientation": "portrait",
        "description_zh": "塞纳河畔露台繁花似锦，鲜红草帽与鲜活毛线篮映衬出明媚温柔的法式夏日。",
    },
    {
        "id": "aic_6565",
        "source": "aic",
        "source_id": 6565,
        "image_id": "",
        "title_zh": "《美国哥特式》",
        "artist_zh": "格兰特·伍德",
        "year": "1930",
        "museum_zh": "芝加哥艺术博物馆",
        "genre": "classical_modern",
        "preferred_orientation": "portrait",
        "description_zh": "农舍尖顶窗前神情肃穆的父女，成为二十世纪最具辨识度的经典人物肖像。",
    },
    # --- 纽约大都会艺术博物馆 (Metropolitan Museum of Art, CC0) ---
    {
        "id": "met_436535",
        "source": "met",
        "source_id": 436535,
        "image_id": "",
        "title_zh": "《麦田里的丝柏树》",
        "artist_zh": "文森特·梵高",
        "year": "1889",
        "museum_zh": "大都会博物馆",
        "genre": "post_impressionism",
        "preferred_orientation": "landscape",
        "description_zh": "普罗旺斯盛夏烈风席卷金黄麦浪，深绿丝柏如火焰般直指翻涌的蔚蓝流云。",
    },
    {
        "id": "met_437133",
        "source": "met",
        "source_id": 437133,
        "image_id": "",
        "title_zh": "《圣阿德雷斯花园》",
        "artist_zh": "克劳德·莫奈",
        "year": "1867",
        "museum_zh": "大都会博物馆",
        "genre": "impressionism",
        "preferred_orientation": "landscape",
        "description_zh": "明艳红花、迎风彩旗与蔚蓝海港层层铺展，色彩明快如一首夏日海风明信片。",
    },
    {
        "id": "met_435809",
        "source": "met",
        "source_id": 435809,
        "image_id": "",
        "title_zh": "《收割者》",
        "artist_zh": "老彼得·勃鲁盖尔",
        "year": "1565",
        "museum_zh": "大都会博物馆",
        "genre": "landscape",
        "preferred_orientation": "landscape",
        "description_zh": "十六世纪丰收盛夏的金黄麦田与梨树树荫，农人小憩间尽显人间烟火与辽阔自然。",
    },
    {
        "id": "met_438817",
        "source": "met",
        "source_id": 438817,
        "image_id": "",
        "title_zh": "《舞蹈课》",
        "artist_zh": "埃德加·德加",
        "year": "1874",
        "museum_zh": "大都会博物馆",
        "genre": "impressionism",
        "preferred_orientation": "landscape",
        "description_zh": "排练厅木地板上的芭蕾舞者与柔和自然光，定格了幕后最松弛真实的优雅瞬间。",
    },
    {
        "id": "met_437127",
        "source": "met",
        "source_id": 437127,
        "image_id": "",
        "title_zh": "《睡莲池上的桥》",
        "artist_zh": "克劳德·莫奈",
        "year": "1899",
        "museum_zh": "大都会博物馆",
        "genre": "impressionism",
        "preferred_orientation": "portrait",
        "description_zh": "吉维尼花园里拱起的日式木桥横跨碧绿莲池，树影与繁花在波光中层层叠叠。",
    },
    {
        "id": "met_438007",
        "source": "met",
        "source_id": 438007,
        "image_id": "",
        "title_zh": "《鸢尾花小径》",
        "artist_zh": "克劳德·莫奈",
        "year": "1914",
        "museum_zh": "大都会博物馆",
        "genre": "landscape",
        "preferred_orientation": "portrait",
        "description_zh": "莫奈晚年在自家花园里挥洒浓烈笔触，让蓝紫鸢尾与嫩绿枝叶化作沉浸花海。",
    },
    {
        "id": "met_437980",
        "source": "met",
        "source_id": 437980,
        "image_id": "",
        "title_zh": "《丝柏树》",
        "artist_zh": "文森特·梵高",
        "year": "1889",
        "museum_zh": "大都会博物馆",
        "genre": "post_impressionism",
        "preferred_orientation": "portrait",
        "description_zh": "厚重旋转的油彩堆叠出如黑绿方尖碑般耸立的丝柏，在南法晴空下静默燃烧。",
    },
    {
        "id": "met_436532",
        "source": "met",
        "source_id": 436532,
        "image_id": "",
        "title_zh": "《戴草帽的自画像》",
        "artist_zh": "文森特·梵高",
        "year": "1887",
        "museum_zh": "大都会博物馆",
        "genre": "post_impressionism",
        "preferred_orientation": "portrait",
        "description_zh": "巴黎时期的梵高以明亮黄蓝互补短笔触描摹自己，眼神清澈而执着。",
    },
    {
        "id": "met_437881",
        "source": "met",
        "source_id": 437881,
        "image_id": "",
        "title_zh": "《持水壶的年轻女子》",
        "artist_zh": "约翰内斯·维米尔",
        "year": "1662",
        "museum_zh": "大都会博物馆",
        "genre": "classical_modern",
        "preferred_orientation": "portrait",
        "description_zh": "清晨日光穿过荷兰彩色玻璃窗，为蓝黄衣裙与银质水壶镀上一层静谧珍珠光泽。",
    },
)


# ========== 智能柔和构图与装裱引擎（告别生硬裁切） ==========

def _compute_saliency_1d_profile(
    img: Image.Image,
    axis: str,
) -> List[float]:
    """
    计算纯 Pillow 轻量显著性一维能量分布（axis='x' 或 'y'）：
    结合边缘结构强度（FIND_EDGES）+ 色彩饱和度（HSV S）+ 构图黄金区域先验，
    速度 < 15ms，无 NumPy 依赖。
    """
    small_w, small_h = 96, 96
    small = img.convert("RGB").resize((small_w, small_h), Image.Resampling.BILINEAR)
    edges = small.convert("L").filter(ImageFilter.FIND_EDGES)
    sat = small.convert("HSV").split()[1]

    e_bytes = edges.tobytes()
    s_bytes = sat.tobytes()

    if axis == "x":
        profile = [0.0] * small_w
        for y in range(small_h):
            # 略微偏向中上部（画面重心/人像脸部多在 25%~65% 高度）
            y_norm = y / float(small_h - 1)
            y_weight = 1.0 + 0.35 * max(0.0, 1.0 - abs(y_norm - 0.42) * 2.0)
            row_off = y * small_w
            for x in range(small_w):
                idx = row_off + x
                val = (0.62 * e_bytes[idx] + 0.38 * s_bytes[idx]) * y_weight
                profile[x] += val
        return profile
    else:
        profile = [0.0] * small_h
        for y in range(small_h):
            # 上三分之一温和先验，避免裁切人物头部或建筑屋顶
            y_norm = y / float(small_h - 1)
            y_prior = 1.0 + 0.25 * max(0.0, 1.0 - abs(y_norm - 0.38) * 1.8)
            row_off = y * small_w
            s_row = 0.0
            for x in range(small_w):
                idx = row_off + x
                s_row += 0.62 * e_bytes[idx] + 0.38 * s_bytes[idx]
            profile[y] = s_row * y_prior
        return profile


def smart_saliency_crop(img: Image.Image, area_w: int, area_h: int) -> Image.Image:
    """
    显著性焦点智能裁切：缩放至铺满目标区后，沿多余轴滑动裁切窗口寻找能量最高的主体区域，
    避免盲目居中裁切把人物头顶、画作焦点或主体裁掉。
    """
    src = img.convert("RGB")
    img_w, img_h = src.size
    if img_w <= 0 or img_h <= 0:
        raise RuntimeError(f"图片尺寸非法: {src.size}")

    scale = max(area_w / img_w, area_h / img_h)
    draw_w = max(area_w, int(round(img_w * scale)))
    draw_h = max(area_h, int(round(img_h * scale)))
    resized = src.resize((draw_w, draw_h), Image.Resampling.LANCZOS)

    left = 0
    top = 0

    if draw_w > area_w:
        prof = _compute_saliency_1d_profile(resized, axis="x")
        n = len(prof)
        win = max(1, min(n, int(round(n * (area_w / float(draw_w))))))
        best_i = (n - win) // 2
        best_score = -1.0
        cur = sum(prof[:win])
        # 加入极轻的居中稳定项，防止纯空背景时跑到最边角
        center_i = (n - win) / 2.0
        for i in range(0, n - win + 1):
            if i > 0:
                cur += prof[i + win - 1] - prof[i - 1]
            dist_pen = 1.0 - 0.06 * abs(i - center_i) / max(1.0, n / 2.0)
            sc = cur * dist_pen
            if sc > best_score:
                best_score = sc
                best_i = i
        left = int(round((best_i / float(n)) * draw_w))
        left = max(0, min(draw_w - area_w, left))

    if draw_h > area_h:
        prof = _compute_saliency_1d_profile(resized, axis="y")
        n = len(prof)
        win = max(1, min(n, int(round(n * (area_h / float(draw_h))))))
        best_i = (n - win) // 2
        best_score = -1.0
        cur = sum(prof[:win])
        center_i = (n - win) * 0.42  # 略偏上稳定点
        for i in range(0, n - win + 1):
            if i > 0:
                cur += prof[i + win - 1] - prof[i - 1]
            dist_pen = 1.0 - 0.06 * abs(i - center_i) / max(1.0, n / 2.0)
            sc = cur * dist_pen
            if sc > best_score:
                best_score = sc
                best_i = i
        top = int(round((best_i / float(n)) * draw_h))
        top = max(0, min(draw_h - area_h, top))

    return resized.crop((left, top, left + area_w, top + area_h))


def render_museum_mat(
    img: Image.Image,
    area_w: int,
    area_h: int,
    gold_accent: bool = True,
) -> Image.Image:
    """
    美术馆卡纸装裱模式（Passe-Partout Gallery Mat）：
    - 100% 完整保留原画，零生硬裁切；
    - 四周留出温润画廊卡纸白底（在 Spectra 6 上干净通透无杂点）+ 双层精致细画框线（外墨细线 + 内金赭/墨细边），
      让竖构图或方构图画作在横屏上也像美术馆实体装裱展品。
    """
    src = img.convert("RGB")
    img_w, img_h = src.size
    if img_w <= 0 or img_h <= 0:
        raise RuntimeError(f"图片尺寸非法: {src.size}")

    # 协调的卡纸留白（保证最小留白同时留足画面面积）
    pad_y = max(12, min(22, int(round(area_h * 0.045))))
    pad_x = max(16, min(28, int(round(area_w * 0.04))))
    inner_w = max(32, area_w - 2 * pad_x)
    inner_h = max(32, area_h - 2 * pad_y)

    scale = min(inner_w / float(img_w), inner_h / float(img_h))
    draw_w = max(1, min(inner_w, int(round(img_w * scale))))
    draw_h = max(1, min(inner_h, int(round(img_h * scale))))
    resized = src.resize((draw_w, draw_h), Image.Resampling.LANCZOS)

    # 干净纯白偏暖卡纸底（映射至 E6 纯白，避免四周出现灰点抖动）
    mat_bg = (248, 248, 246)
    canvas = Image.new("RGB", (area_w, area_h), mat_bg)

    x0 = (area_w - draw_w) // 2
    y0 = (area_h - draw_h) // 2
    x1 = x0 + draw_w - 1
    y1 = y0 + draw_h - 1

    draw = ImageDraw.Draw(canvas)
    # 1) 外层极细卡纸压痕框（距画面 5px）
    outer_gap = 5
    if x0 >= outer_gap + 2 and y0 >= outer_gap + 2:
        draw.rectangle(
            [x0 - outer_gap, y0 - outer_gap, x1 + outer_gap, y1 + outer_gap],
            outline=(35, 38, 42),
            width=1,
        )

    # 2) 内层轻暖金/深墨描边衬托画作边缘
    if gold_accent and x0 >= 2 and y0 >= 2:
        draw.rectangle([x0 - 2, y0 - 2, x1 + 2, y1 + 2], outline=(218, 186, 56), width=1)
    if x0 >= 1 and y0 >= 1:
        draw.rectangle([x0 - 1, y0 - 1, x1 + 1, y1 + 1], outline=(24, 26, 30), width=1)

    canvas.paste(resized, (x0, y0))
    return canvas


def render_contain_white(
    img: Image.Image,
    area_w: int,
    area_h: int,
) -> Image.Image:
    """
    原比例完整显示（零裁切 · 纯白留空）：
    按原图精确宽高比等比缩放至贴满高度或宽度，多余区域留干净纯白（与 E6 底栏自然融合，最大化画面面积）。
    """
    src = img.convert("RGB")
    src_w, src_h = src.size
    if src_w <= 0 or src_h <= 0:
        raise RuntimeError(f"图片尺寸非法: {src.size}")
    scale = min(area_w / float(src_w), area_h / float(src_h))
    dw = max(1, min(area_w, int(round(src_w * scale))))
    dh = max(1, min(area_h, int(round(src_h * scale))))
    resized = src.resize((dw, dh), Image.Resampling.LANCZOS)
    bg = Image.new("RGB", (area_w, area_h), (255, 255, 255))
    bg.paste(resized, ((area_w - dw) // 2, (area_h - dh) // 2))
    return bg


def resolve_framing_action(
    framing_mode: str,
    src_w: int,
    src_h: int,
    area_w: int,
    area_h: int,
) -> str:
    """
    根据构图模式与原图/目标尺寸，决定最终执行动作：
    返回 "contain" | "museum_mat" | "smart_cover" | "cover"。
    """
    mode = str(framing_mode or "smart_mat").strip().lower()
    if mode in ("contain", "cover", "museum_mat", "smart_cover"):
        return mode

    is_portrait_src = src_h > src_w
    is_portrait_dst = area_h > area_w
    src_ar = src_w / float(max(1, src_h))
    dst_ar = area_w / float(max(1, area_h))
    ratio_diff = max(src_ar / dst_ar, dst_ar / src_ar)

    if mode == "portrait_contain":
        # 所有竖版图片 100% 原比例留白不裁切；横图放在竖屏也原比例留白；横图放横屏则智能焦点铺满
        if is_portrait_src or is_portrait_dst:
            return "contain"
        if ratio_diff <= 1.35:
            return "smart_cover"
        return "contain"

    # 默认 smart_mat：
    # - 竖版图片仅在竖屏且比例几乎完全一致（<=1.06）时才微调铺满，否则一律完整卡纸展示绝不生硬裁切；
    # - 横版图片比例差异 <= 1.25 时智能焦点铺满，差异更大时完整美术馆卡纸装裱。
    if is_portrait_src:
        if is_portrait_dst and ratio_diff <= 1.06:
            return "smart_cover"
        return "museum_mat"

    if ratio_diff <= 1.25:
        return "smart_cover"
    return "museum_mat"


def fit_image_adaptive(
    img: Image.Image,
    area_w: int,
    area_h: int,
    framing_mode: str = "smart_mat",
    gold_accent: bool = False,
) -> Tuple[Image.Image, str]:
    """
    统一构图装裱入口，返回 (fitted_rgb, applied_mode)：
    - portrait_contain：竖版图片 100% 原比例纯白留空绝不裁切，横图在横屏下智能铺满。
    - contain：全部图片 100% 原比例纯白留空，零裁切。
    - smart_mat：横图比例接近时智能焦点铺满；竖图或比例悬殊时自动美术馆卡纸装裱完整呈现。
    - museum_mat：始终完整美术馆卡纸装裱。
    - smart_cover：始终智能焦点铺满。
    - cover：兼容旧版中心裁剪。
    """
    src_w, src_h = img.size
    if src_w <= 0 or src_h <= 0:
        raise RuntimeError(f"图片尺寸非法: {img.size}")

    action = resolve_framing_action(framing_mode, src_w, src_h, area_w, area_h)

    if action == "contain":
        return render_contain_white(img, area_w, area_h), "contain"

    if action == "cover":
        scale = max(area_w / src_w, area_h / src_h)
        dw = max(area_w, int(round(src_w * scale)))
        dh = max(area_h, int(round(src_h * scale)))
        resized = img.convert("RGB").resize((dw, dh), Image.Resampling.LANCZOS)
        left = max(0, (dw - area_w) // 2)
        top = max(0, (dh - area_h) // 2)
        return resized.crop((left, top, left + area_w, top + area_h)), "cover"

    if action == "museum_mat":
        return render_museum_mat(img, area_w, area_h, gold_accent=gold_accent), "museum_mat"

    return smart_saliency_crop(img, area_w, area_h), "smart_cover"


# ========== 油画专属 Spectra 6 六色显色优化 ==========

_OIL_SHADOW_LIFT_LUT: List[int] = [
    min(255, int(round(((i / 255.0) ** 0.88) * 255.0))) for i in range(256)
]


def optimize_oil_painting_for_e6(
    img: Image.Image,
    enhance_strength: str = "medium",
) -> Image.Image:
    """
    针对 7.3" Spectra 6 六色墨水屏的油画专属画质优化：
    1. 温和暗部提亮（gamma 0.88），避免古典/夜景油画深色笔触在六色屏上糊成死黑块；
    2. 轻微反差与矿物颜料饱和度增强，还原油彩层次；
    3. 适度 UnsharpMask 增强油画厚涂笔触质感。
    """
    out = img.convert("RGB")
    if enhance_strength == "light":
        sat, con, sharp_pct = 1.14, 1.04, 90
    elif enhance_strength == "strong":
        sat, con, sharp_pct = 1.34, 1.12, 160
    else:
        sat, con, sharp_pct = 1.24, 1.08, 125

    # 暗部细节提亮
    out = out.point(_OIL_SHADOW_LIFT_LUT * 3)
    out = ImageOps.autocontrast(out, cutoff=1)
    out = ImageEnhance.Color(out).enhance(sat)
    out = ImageEnhance.Contrast(out).enhance(con)
    out = out.filter(ImageFilter.UnsharpMask(radius=1.3, percent=sharp_pct, threshold=4))
    return out


# ========== 博物馆油画拉取、本地缓存与动态发现 ==========

def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _catalog_file(cache_dir: Path) -> Path:
    return cache_dir / "catalog.json"


def _prefs_file(cache_dir: Path) -> Path:
    return cache_dir / "preferences.json"


def load_painting_preferences(cache_dir: Path) -> Dict[str, Any]:
    """读取用户对世界油画的偏好设置（liked_ids 喜欢列表、disliked_ids 永久屏蔽列表、自动同步记录）。"""
    base: Dict[str, Any] = {
        "liked_ids": [],
        "disliked_ids": [],
        "last_auto_sync_date": "",
    }
    p = _prefs_file(cache_dir)
    if not p.is_file():
        return base
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            liked = [str(x).strip() for x in (raw.get("liked_ids") or []) if str(x).strip()]
            disliked = [str(x).strip() for x in (raw.get("disliked_ids") or []) if str(x).strip()]
            # 去重且 disliked 优先于 liked
            disliked_set = set(disliked)
            base["liked_ids"] = list(dict.fromkeys(x for x in liked if x not in disliked_set))
            base["disliked_ids"] = list(dict.fromkeys(disliked))
            base["last_auto_sync_date"] = str(raw.get("last_auto_sync_date") or "").strip()
    except Exception:
        pass
    return base


def save_painting_preferences(cache_dir: Path, prefs: Dict[str, Any]) -> Dict[str, Any]:
    disliked = list(dict.fromkeys(str(x).strip() for x in (prefs.get("disliked_ids") or []) if str(x).strip()))
    disliked_set = set(disliked)
    liked = list(dict.fromkeys(
        str(x).strip() for x in (prefs.get("liked_ids") or [])
        if str(x).strip() and str(x).strip() not in disliked_set
    ))
    clean = {
        "liked_ids": liked,
        "disliked_ids": disliked,
        "last_auto_sync_date": str(prefs.get("last_auto_sync_date") or "").strip(),
    }
    _atomic_write_json(_prefs_file(cache_dir), clean)
    return clean


def load_painting_catalog(cache_dir: Path, include_disliked: bool = False) -> List[Dict[str, Any]]:
    """
    合并内置 21 幅精选油画与本地已缓存/新发现的 catalog.json。
    自动过滤用户已 dislike 删除的作品，并附加 local_path、is_cached、liked 字段。
    """
    prefs = load_painting_preferences(cache_dir)
    liked_set = set(prefs["liked_ids"])
    disliked_set = set(prefs["disliked_ids"])

    merged: Dict[str, Dict[str, Any]] = {}
    for item in CURATED_OIL_PAINTINGS:
        merged[item["id"]] = dict(item)

    cat_path = _catalog_file(cache_dir)
    if cat_path.is_file():
        try:
            saved = json.loads(cat_path.read_text(encoding="utf-8"))
            if isinstance(saved, list):
                for entry in saved:
                    if isinstance(entry, dict) and entry.get("id"):
                        pid = str(entry["id"])
                        if pid in merged:
                            # 保留内置中文策划文案，同时合并已发现的尺寸/image_id/cached信息
                            for k in ("image_id", "image_url", "width", "height", "orientation", "cached_at", "title_en", "artist_en"):
                                if entry.get(k):
                                    merged[pid][k] = entry[k]
                        else:
                            merged[pid] = dict(entry)
        except Exception:
            pass

    out: List[Dict[str, Any]] = []
    for pid, entry in merged.items():
        if not include_disliked and pid in disliked_set:
            continue
        img_file = cache_dir / f"{pid}.jpg"
        entry["local_path"] = str(img_file)
        entry["is_cached"] = img_file.is_file() and img_file.stat().st_size > 2048
        entry["liked"] = pid in liked_set
        out.append(entry)
    return out


def _save_catalog_entries(cache_dir: Path, entries: List[Dict[str, Any]]) -> None:
    clean: List[Dict[str, Any]] = []
    for e in entries:
        copy_e = {k: v for k, v in e.items() if k not in ("local_path", "is_cached", "liked")}
        clean.append(copy_e)
    _atomic_write_json(_catalog_file(cache_dir), clean)


def _normalize_painting_id(painting_id: str) -> str:
    pid = str(painting_id or "").strip()
    if pid.startswith("oil_"):
        pid = pid[4:]
    return pid


def set_painting_like(cache_dir: Path, painting_id: str, liked: bool = True) -> Dict[str, Any]:
    """标记或取消喜欢某幅油画（喜欢的作品在每日轮播与随机换画中获得优先权重）。"""
    pid = _normalize_painting_id(painting_id)
    if not pid:
        return {"ok": False, "error": "缺少 painting_id"}
    prefs = load_painting_preferences(cache_dir)
    liked_list = [x for x in prefs["liked_ids"] if x != pid]
    if liked:
        liked_list.append(pid)
        # 若用户重新喜欢，从屏蔽列表移除
        prefs["disliked_ids"] = [x for x in prefs["disliked_ids"] if x != pid]
    prefs["liked_ids"] = liked_list
    saved = save_painting_preferences(cache_dir, prefs)
    return {
        "ok": True,
        "painting_id": pid,
        "liked": pid in saved["liked_ids"],
        "liked_total": len(saved["liked_ids"]),
    }


def dislike_and_delete_painting(cache_dir: Path, painting_id: str) -> Dict[str, Any]:
    """
    用户点击「不喜欢」：
    1. 物理删除本地缓存原图与缩略图；
    2. 从 catalog.json 中移除该作品；
    3. 永久写入 preferences.json 的 disliked_ids 黑名单，避免后续重复拉取。
    """
    pid = _normalize_painting_id(painting_id)
    if not pid:
        return {"ok": False, "error": "缺少 painting_id"}

    deleted_file = False
    img_file = cache_dir / f"{pid}.jpg"
    if img_file.is_file():
        try:
            img_file.unlink()
            deleted_file = True
        except Exception:
            pass
    thumb_file = cache_dir / "thumbs" / f"{pid}.jpg"
    if thumb_file.is_file():
        try:
            thumb_file.unlink()
        except Exception:
            pass

    prefs = load_painting_preferences(cache_dir)
    prefs["liked_ids"] = [x for x in prefs["liked_ids"] if x != pid]
    if pid not in prefs["disliked_ids"]:
        prefs["disliked_ids"].append(pid)
    saved_prefs = save_painting_preferences(cache_dir, prefs)

    # 同步清理 catalog.json 中的条目
    catalog = load_painting_catalog(cache_dir, include_disliked=False)
    _save_catalog_entries(cache_dir, [e for e in catalog if e.get("id") != pid])

    return {
        "ok": True,
        "painting_id": pid,
        "deleted_file": deleted_file,
        "disliked_total": len(saved_prefs["disliked_ids"]),
        "cached_total": sum(1 for e in catalog if e.get("is_cached") and e.get("id") != pid),
    }


def get_or_create_painting_thumb(cache_dir: Path, painting_id: str, max_side: int = 360) -> Optional[Path]:
    """为 Web 画廊网格生成/读取轻量 JPEG 缩略图（约 15~25KB），加速手机端浏览。"""
    pid = _normalize_painting_id(painting_id)
    if not pid or "/" in pid or "\\" in pid or ".." in pid:
        return None
    src = cache_dir / f"{pid}.jpg"
    if not src.is_file():
        return None
    thumb_dir = cache_dir / "thumbs"
    thumb_dir.mkdir(parents=True, exist_ok=True)
    thumb = thumb_dir / f"{pid}.jpg"
    if thumb.is_file() and thumb.stat().st_mtime >= src.stat().st_mtime and thumb.stat().st_size > 512:
        return thumb
    try:
        with Image.open(src) as im:
            rgb = ImageOps.exif_transpose(im).convert("RGB")
            rgb.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            tmp = thumb.with_suffix(".jpg.tmp")
            rgb.save(tmp, format="JPEG", quality=82, optimize=True)
            os.replace(tmp, thumb)
        return thumb
    except Exception:
        return src


def list_paintings(
    cache_dir: Path,
    filter_mode: str = "all",
    cached_only: bool = True,
) -> List[Dict[str, Any]]:
    """返回供 Web 端「油画馆藏管理 / 喜欢与删除」展示的列表（喜欢的置顶，其次按最新缓存倒序）。"""
    catalog = load_painting_catalog(cache_dir)
    fmode = str(filter_mode or "all").strip().lower()
    items: List[Dict[str, Any]] = []
    for e in catalog:
        if cached_only and not e.get("is_cached"):
            continue
        if fmode == "liked" and not e.get("liked"):
            continue
        items.append(
            {
                "id": e["id"],
                "title_zh": e.get("title_zh", ""),
                "artist_zh": e.get("artist_zh", ""),
                "year": e.get("year", ""),
                "museum_zh": e.get("museum_zh", ""),
                "genre": e.get("genre", ""),
                "description_zh": e.get("description_zh", ""),
                "orientation": e.get("orientation") or e.get("preferred_orientation", "landscape"),
                "is_cached": bool(e.get("is_cached")),
                "liked": bool(e.get("liked")),
                "cached_at": e.get("cached_at", ""),
            }
        )
    # 喜欢的排在前面，其次按最新缓存时间倒序
    items.sort(key=lambda x: (0 if x["liked"] else 1, "" if not x["cached_at"] else x["cached_at"]), reverse=False)
    # 对同一 liked 分组内部按 cached_at 倒序
    liked_group = sorted([x for x in items if x["liked"]], key=lambda x: x["cached_at"] or "", reverse=True)
    other_group = sorted([x for x in items if not x["liked"]], key=lambda x: x["cached_at"] or "", reverse=True)
    return liked_group + other_group


def _resolve_aic_image_url(entry: Dict[str, Any], timeout: float = 12.0) -> Tuple[Optional[str], str]:
    """解析芝加哥艺术博物馆 IIIF 高清图地址。"""
    image_id = str(entry.get("image_id") or "").strip()
    source_id = entry.get("source_id")
    if not image_id and source_id:
        resp = requests.get(
            f"https://api.artic.edu/api/v1/artworks/{source_id}",
            params={"fields": "id,title,artist_title,date_display,image_id"},
            headers=MUSEUM_HEADERS,
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json().get("data") or {}
        image_id = str(data.get("image_id") or "").strip()
        if image_id:
            entry["image_id"] = image_id
    if not image_id:
        return None, "AIC 作品缺少 image_id"
    return f"https://www.artic.edu/iiif/2/{image_id}/full/1200,/0/default.jpg", ""


def _resolve_met_image_url(entry: Dict[str, Any], timeout: float = 12.0) -> Tuple[Optional[str], str]:
    """解析纽约大都会博物馆 CC0 高清图地址。"""
    existing = str(entry.get("image_url") or "").strip()
    if existing.startswith("http"):
        return existing, ""
    source_id = entry.get("source_id")
    if not source_id:
        return None, "Met 作品缺少 source_id"
    resp = requests.get(
        f"https://collectionapi.metmuseum.org/public/collection/v1/objects/{source_id}",
        headers=MUSEUM_HEADERS,
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    img_url = str(data.get("primaryImageSmall") or data.get("primaryImage") or "").strip()
    if not img_url:
        return None, f"Met 作品 {source_id} 未提供开放下载图"
    entry["image_url"] = img_url
    return img_url, ""


def ensure_painting_downloaded(
    entry: Dict[str, Any],
    cache_dir: Path,
    timeout: float = 20.0,
) -> Tuple[Optional[Path], str]:
    """
    确保指定油画已下载到本地 /data/paintings_cache/{id}.jpg；
    已存在则直接命中缓存（0 网络请求）。
    """
    cache_dir.mkdir(parents=True, exist_ok=True)
    pid = str(entry["id"])
    target = cache_dir / f"{pid}.jpg"
    if target.is_file() and target.stat().st_size > 2048:
        return target, ""

    source = str(entry.get("source") or "aic").strip().lower()
    urls_to_try: List[str] = []
    try:
        if source == "aic":
            u, err = _resolve_aic_image_url(entry, timeout=min(timeout, 12.0))
            if err or not u:
                return None, err or "无法获取 AIC 图片链接"
            urls_to_try.append(u)
            # 若 1200px 尺寸失败，自动回退 843px
            if "/full/1200,/" in u:
                urls_to_try.append(u.replace("/full/1200,/", "/full/843,/"))
        elif source == "met":
            u, err = _resolve_met_image_url(entry, timeout=min(timeout, 12.0))
            if err or not u:
                return None, err or "无法获取 Met 图片链接"
            urls_to_try.append(u)
        else:
            u = str(entry.get("image_url") or "").strip()
            if u:
                urls_to_try.append(u)
    except Exception as exc:
        return None, f"请求博物馆元数据失败：{exc}"

    last_err = "下载图片失败"
    for url in urls_to_try:
        try:
            r = requests.get(url, headers=MUSEUM_HEADERS, timeout=timeout)
            if r.status_code != 200 or not r.content:
                last_err = f"HTTP {r.status_code}"
                continue
            with Image.open(io.BytesIO(r.content)) as im:
                rgb = ImageOps.exif_transpose(im).convert("RGB")
                w, h = rgb.size
                if w < 180 or h < 180:
                    last_err = f"图片分辨率过低 ({w}x{h})"
                    continue
                # 控制单张缓存长边 <= 1400px，兼顾清晰度与 NAS 空间
                if max(w, h) > 1400:
                    rgb.thumbnail((1400, 1400), Image.Resampling.LANCZOS)
                    w, h = rgb.size
                tmp = target.with_suffix(".jpg.tmp")
                rgb.save(tmp, format="JPEG", quality=92, optimize=True)
                os.replace(tmp, target)
                entry["width"] = w
                entry["height"] = h
                entry["orientation"] = "landscape" if w >= h else "portrait"
                entry["cached_at"] = dt.datetime.now().isoformat(timespec="seconds")
                return target, ""
        except Exception as exc:
            last_err = str(exc)

    return None, last_err


def _translate_painting_meta_with_gemini(
    title_en: str,
    artist_en: str,
    year: str,
    api_channels: Sequence[Dict[str, Any]],
    timeout: float = 12.0,
) -> Optional[Tuple[str, str, str]]:
    """可选：复用现有免费 Gemini 通道为新发现的博物馆油画生成中文名、画家名与 25 字简短艺术导览。"""
    if not api_channels:
        return None
    prompt = (
        f"请将这幅世界油画信息整理为中文，仅返回严格 JSON（不要多余文字）：\n"
        f"作品英文名：{title_en}\n画家：{artist_en}\n年代：{year}\n"
        '格式：{"title_zh": "《中文画名》", "artist_zh": "中文画家名", "description_zh": "一句优雅简短的中文赏析（18~30个汉字）"}'
    )
    for ch in api_channels:
        api_url = str(ch.get("api_url") or "").strip()
        api_key = str(ch.get("api_key") or "").strip()
        model_name = str(ch.get("model_name") or "").strip()
        if not api_url or not model_name or api_key in ("", "YOUR_GEMINI_API_KEY"):
            continue
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        try:
            resp = requests.post(
                api_url,
                headers=headers,
                json={"model": model_name, "messages": [{"role": "user", "content": prompt}], "temperature": 0.3},
                timeout=timeout,
            )
            if resp.status_code != 200:
                continue
            raw = resp.json()["choices"][0]["message"]["content"].strip()
            m = re.search(r"\{.*\}", raw, flags=re.DOTALL)
            if not m:
                continue
            obj = json.loads(m.group(0))
            t = str(obj.get("title_zh") or "").strip()
            a = str(obj.get("artist_zh") or "").strip()
            d = str(obj.get("description_zh") or "").strip()
            if t and d:
                return t[:30], (a or artist_en)[:20], d[:45]
        except Exception:
            continue
    return None


_DISCOVERY_THEMES: Tuple[Tuple[str, str], ...] = (
    ("oil on canvas impressionism landscape", "impressionism"),
    ("oil on canvas Monet Renoir Degas", "impressionism"),
    ("oil on canvas post impressionism Van Gogh", "post_impressionism"),
    ("oil on canvas seascape ocean harbor boats", "landscape"),
    ("oil on canvas countryside village river", "landscape"),
    ("oil on canvas autumn forest mountain", "landscape"),
    ("oil on canvas winter snow landscape", "landscape"),
    ("oil on canvas sunset sky clouds", "landscape"),
    ("oil on canvas still life flowers bouquet", "classical_modern"),
    ("oil on canvas garden bridge meadow", "impressionism"),
)

_ZH_TO_EN_ART_DICT: Tuple[Tuple[str, str], ...] = (
    ("戴珍珠耳环的少女", "Girl with a Pearl Earring Vermeer"),
    ("大碗岛的星期天下午", "Sunday on La Grande Jatte Seurat"),
    ("阿尔勒的卧室", "The Bedroom Van Gogh"),
    ("日出印象", "Impression Sunrise Monet"),
    ("最后的晚餐", "Last Supper"),
    ("蒙娜丽莎", "Mona Lisa"),
    ("星月夜", "Starry Night Van Gogh"),
    ("星空", "Starry Night Van Gogh"),
    ("向日葵", "Sunflowers Van Gogh"),
    ("鸢尾花", "Irises Van Gogh"),
    ("麦田", "Wheat Field Van Gogh"),
    ("杏花", "Almond Blossom Van Gogh"),
    ("丝柏树", "Cypresses Van Gogh"),
    ("睡莲", "Water Lilies Monet"),
    ("干草堆", "Haystacks Monet"),
    ("撑阳伞的女人", "Woman with a Parasol Monet"),
    ("鲁昂大教堂", "Rouen Cathedral Monet"),
    ("夜游者", "Nighthawks Hopper"),
    ("拾穗者", "The Gleaners Millet"),
    ("夜巡", "Night Watch Rembrandt"),
    ("呐喊", "The Scream Munch"),
    ("舞蹈课", "Dance Class Degas"),
    ("芭蕾舞女", "Ballet Dancers Degas"),
    ("美国哥特式", "American Gothic Grant Wood"),
    ("圣维克多山", "Mont Sainte-Victoire Cezanne"),
    ("巴别塔", "Tower of Babel Bruegel"),
    ("收割者", "The Harvesters Bruegel"),
    ("大溪地", "Tahiti Gauguin"),
    ("莫奈", "Monet"),
    ("梵高", "Van Gogh"),
    ("雷诺阿", "Renoir"),
    ("德加", "Degas"),
    ("塞尚", "Cezanne"),
    ("高更", "Gauguin"),
    ("修拉", "Seurat"),
    ("马奈", "Manet"),
    ("毕沙罗", "Pissarro"),
    ("维米尔", "Vermeer"),
    ("伦勃朗", "Rembrandt"),
    ("透纳", "Turner"),
    ("康定斯基", "Kandinsky"),
    ("克里姆特", "Klimt"),
    ("毕加索", "Picasso"),
    ("拉斐尔", "Raphael"),
    ("米勒", "Millet"),
    ("库尔贝", "Courbet"),
    ("康斯特布尔", "Constable"),
    ("萨金特", "Sargent"),
    ("霍珀", "Hopper"),
    ("勃鲁盖尔", "Bruegel"),
    ("鲁本斯", "Rubens"),
    ("戈雅", "Goya"),
    ("卡拉瓦乔", "Caravaggio"),
    ("马蒂斯", "Matisse"),
    ("海景", "seascape ocean"),
    ("日落", "sunset"),
    ("雪景", "winter snow"),
    ("秋景", "autumn forest"),
    ("花卉", "flowers still life"),
    ("静物", "still life"),
    ("风景", "landscape"),
    ("油画", "oil painting"),
)


def _contains_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in str(text or ""))


def _translate_query_to_english(
    query: str,
    api_channels: Optional[Sequence[Dict[str, Any]]] = None,
    timeout: float = 8.0,
) -> str:
    """将用户输入的中文油画名/画家名精准转为英文博物馆检索关键词（优先 Gemini，自动回退内置词典）。"""
    q = str(query or "").strip()
    if not q or not _contains_cjk(q):
        return q

    # 1) 若命中内置词典，先构造高置信度映射；若整句完全被词典覆盖则零延迟返回
    dict_hits: List[str] = []
    remaining = q
    for zh, en in _ZH_TO_EN_ART_DICT:
        if zh in remaining:
            dict_hits.append(en)
            remaining = remaining.replace(zh, " ")
    if dict_hits and not _contains_cjk(remaining):
        # 去重拼接
        tokens = list(dict.fromkeys(" ".join(dict_hits).split()))
        return " ".join(tokens)

    # 2) 复用免费 Gemini 渠道翻译任意中文画名/画家
    if api_channels:
        prompt = (
            "请把下面的中文油画名或画家名翻译成最适合欧美博物馆英文 API 搜索的简短英文关键词"
            "（只返回英文关键词本身，不要解释、不要引号、不超过 6 个词）：\n"
            f"{q}"
        )
        for ch in api_channels:
            api_url = str(ch.get("api_url") or "").strip()
            api_key = str(ch.get("api_key") or "").strip()
            model_name = str(ch.get("model_name") or "").strip()
            if not api_url or not model_name or api_key in ("", "YOUR_GEMINI_API_KEY"):
                continue
            headers = {"Content-Type": "application/json"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            try:
                resp = requests.post(
                    api_url,
                    headers=headers,
                    json={"model": model_name, "messages": [{"role": "user", "content": prompt}], "temperature": 0.1},
                    timeout=timeout,
                )
                if resp.status_code == 200:
                    raw = resp.json()["choices"][0]["message"]["content"].strip()
                    clean = re.sub(r"[\"'`《》\r\n]+", " ", raw).strip()
                    if clean and not _contains_cjk(clean):
                        return clean[:64]
            except Exception:
                continue

    if dict_hits:
        return " ".join(list(dict.fromkeys(" ".join(dict_hits).split())))
    return q


def _search_aic_oil_paintings(
    query_en: str,
    existing_ids: set[str],
    disliked_ids: set[str],
    limit: int = 3,
    page: int = 1,
    strict_oil: bool = True,
    api_channels: Optional[Sequence[Dict[str, Any]]] = None,
    cache_dir: Optional[Path] = None,
    genre_hint: str = "landscape",
) -> List[Dict[str, Any]]:
    """从芝加哥艺术博物馆 (AIC) 检索公有领域油画并下载缓存。"""
    if cache_dir is None:
        return []
    found: List[Dict[str, Any]] = []
    try:
        resp = requests.get(
            "https://api.artic.edu/api/v1/artworks/search",
            params={
                "q": query_en,
                "query[term][is_public_domain]": "true",
                "fields": "id,title,artist_title,date_display,image_id,medium_display,artwork_type_title",
                "limit": min(25, max(10, limit * 5)),
                "page": max(1, int(page)),
            },
            headers=MUSEUM_HEADERS,
            timeout=12.0,
        )
        if resp.status_code != 200:
            return []
        for row in (resp.json().get("data") or []):
            if len(found) >= limit:
                break
            aid = row.get("id")
            img_id = str(row.get("image_id") or "").strip()
            medium = str(row.get("medium_display") or "").lower()
            art_type = str(row.get("artwork_type_title") or "").lower()
            if not aid or not img_id:
                continue
            if strict_oil:
                if "oil" not in medium and "canvas" not in medium and "painting" not in art_type:
                    continue
            else:
                if "painting" not in art_type and "oil" not in medium and "canvas" not in medium and "tempera" not in medium:
                    continue
            pid = f"aic_{aid}"
            if pid in existing_ids or pid in disliked_ids:
                continue

            title_en = str(row.get("title") or "Untitled").strip()
            artist_en = str(row.get("artist_title") or "佚名画家").strip()
            year_str = str(row.get("date_display") or "").strip()[:12]
            tr = _translate_painting_meta_with_gemini(title_en, artist_en, year_str, api_channels or ())
            if tr:
                title_zh, artist_zh, desc_zh = tr
            else:
                title_zh = f"《{title_en[:24]}》"
                artist_zh = artist_en[:20]
                desc_zh = f"{artist_zh}创作于 {year_str or '经典年代'} 的馆藏油画佳作。"

            new_entry: Dict[str, Any] = {
                "id": pid,
                "source": "aic",
                "source_id": int(aid),
                "image_id": img_id,
                "title_en": title_en[:80],
                "artist_en": artist_en[:50],
                "title_zh": title_zh,
                "artist_zh": artist_zh,
                "year": year_str,
                "museum_zh": "芝加哥艺术博物馆",
                "genre": genre_hint,
                "preferred_orientation": "landscape",
                "description_zh": desc_zh,
            }
            p, _ = ensure_painting_downloaded(new_entry, cache_dir=cache_dir)
            if p is not None:
                new_entry["preferred_orientation"] = new_entry.get("orientation", "landscape")
                new_entry["is_cached"] = True
                existing_ids.add(pid)
                found.append(new_entry)
    except Exception:
        pass
    return found


def _search_met_oil_paintings(
    query_en: str,
    existing_ids: set[str],
    disliked_ids: set[str],
    limit: int = 3,
    api_channels: Optional[Sequence[Dict[str, Any]]] = None,
    cache_dir: Optional[Path] = None,
    genre_hint: str = "classical_modern",
) -> List[Dict[str, Any]]:
    """从纽约大都会博物馆 (Met Museum) 检索公有领域油画并下载缓存。"""
    if cache_dir is None:
        return []
    found: List[Dict[str, Any]] = []
    try:
        resp = requests.get(
            "https://collectionapi.metmuseum.org/public/collection/v1/search",
            params={"hasImages": "true", "medium": "Paintings", "q": query_en},
            headers=MUSEUM_HEADERS,
            timeout=12.0,
        )
        if resp.status_code != 200:
            return []
        obj_ids = resp.json().get("objectIDs") or []
        # 最多检查前 15 个对象，控制单次搜索延迟
        for oid in obj_ids[:15]:
            if len(found) >= limit:
                break
            pid = f"met_{oid}"
            if pid in existing_ids or pid in disliked_ids:
                continue
            try:
                r_obj = requests.get(
                    f"https://collectionapi.metmuseum.org/public/collection/v1/objects/{oid}",
                    headers=MUSEUM_HEADERS,
                    timeout=8.0,
                )
                if r_obj.status_code != 200:
                    continue
                obj = r_obj.json()
                if not obj.get("isPublicDomain"):
                    continue
                img_url = str(obj.get("primaryImageSmall") or obj.get("primaryImage") or "").strip()
                if not img_url:
                    continue
                medium = str(obj.get("medium") or "").lower()
                cls_name = str(obj.get("classification") or "").lower()
                if "oil" not in medium and "canvas" not in medium and "painting" not in cls_name:
                    continue

                title_en = str(obj.get("title") or "Untitled").strip()
                artist_en = str(obj.get("artistDisplayName") or "佚名画家").strip() or "佚名画家"
                year_str = str(obj.get("objectDate") or "").strip()[:12]
                tr = _translate_painting_meta_with_gemini(title_en, artist_en, year_str, api_channels or ())
                if tr:
                    title_zh, artist_zh, desc_zh = tr
                else:
                    title_zh = f"《{title_en[:24]}》"
                    artist_zh = artist_en[:20]
                    desc_zh = f"{artist_zh}创作于 {year_str or '经典年代'} 的大都会博物馆馆藏油画。"

                new_entry: Dict[str, Any] = {
                    "id": pid,
                    "source": "met",
                    "source_id": int(oid),
                    "image_url": img_url,
                    "title_en": title_en[:80],
                    "artist_en": artist_en[:50],
                    "title_zh": title_zh,
                    "artist_zh": artist_zh,
                    "year": year_str,
                    "museum_zh": "纽约大都会博物馆",
                    "genre": genre_hint,
                    "preferred_orientation": "landscape",
                    "description_zh": desc_zh,
                }
                p, _ = ensure_painting_downloaded(new_entry, cache_dir=cache_dir)
                if p is not None:
                    new_entry["preferred_orientation"] = new_entry.get("orientation", "landscape")
                    new_entry["is_cached"] = True
                    existing_ids.add(pid)
                    found.append(new_entry)
            except Exception:
                continue
    except Exception:
        pass
    return found


def search_and_fetch_paintings(
    cache_dir: Path,
    query: str,
    limit: int = 3,
    api_channels: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    按用户输入的油画名称或画家名（支持中文/英文）搜索并拉取公有领域油画到本地缓存：
    1. 自动匹配已有馆藏（若未下载则立即补下）；
    2. 自动翻译中文关键词并检索芝加哥艺术博物馆 (AIC) + 纽约大都会博物馆 (Met)；
    3. 自动跳过用户已 dislike 删除的黑名单作品。
    """
    raw_q = str(query or "").strip()
    if not raw_q:
        return {"ok": False, "error": "请输入油画名称或画家名（如：星月夜 / 莫奈 睡莲 / 向日葵）"}

    budget = max(1, min(10, int(limit or 3)))
    prefs = load_painting_preferences(cache_dir)
    disliked_ids = set(prefs["disliked_ids"])
    catalog = load_painting_catalog(cache_dir)
    existing_ids = {str(e["id"]) for e in catalog}

    query_en = _translate_query_to_english(raw_q, api_channels=api_channels)
    q_tokens = [tok.lower() for tok in re.split(r"[\s·,，、]+", raw_q) if tok.strip()]
    en_tokens = [tok.lower() for tok in re.split(r"[\s·,，、]+", query_en) if tok.strip()]

    matched_local: List[Dict[str, Any]] = []
    catalog_dirty = False
    for entry in catalog:
        hay = " ".join(
            str(entry.get(k) or "")
            for k in ("title_zh", "artist_zh", "title_en", "artist_en", "description_zh", "museum_zh")
        ).lower()
        if any(t in hay for t in q_tokens) or (en_tokens and all(t in hay for t in en_tokens[:2])):
            if not entry.get("is_cached"):
                p, _ = ensure_painting_downloaded(entry, cache_dir=cache_dir)
                if p is not None:
                    entry["is_cached"] = True
                    catalog_dirty = True
            if entry.get("is_cached"):
                matched_local.append(entry)

    fetched: List[Dict[str, Any]] = []
    # 先搜 AIC（高清 IIIF 稳定且快）
    aic_hits = _search_aic_oil_paintings(
        query_en=query_en,
        existing_ids=existing_ids,
        disliked_ids=disliked_ids,
        limit=budget,
        page=1,
        strict_oil=False,
        api_channels=api_channels,
        cache_dir=cache_dir,
    )
    fetched.extend(aic_hits)

    # 若 AIC 数量不足，再补搜 Met Museum
    if len(fetched) < budget:
        met_hits = _search_met_oil_paintings(
            query_en=query_en,
            existing_ids=existing_ids,
            disliked_ids=disliked_ids,
            limit=budget - len(fetched),
            api_channels=api_channels,
            cache_dir=cache_dir,
        )
        fetched.extend(met_hits)

    if fetched:
        catalog.extend(fetched)
        catalog_dirty = True

    if catalog_dirty:
        _save_catalog_entries(cache_dir, catalog)

    def _brief(e: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": e["id"],
            "title_zh": e.get("title_zh", ""),
            "artist_zh": e.get("artist_zh", ""),
            "year": e.get("year", ""),
            "museum_zh": e.get("museum_zh", ""),
            "description_zh": e.get("description_zh", ""),
            "liked": bool(e.get("liked")),
            "orientation": e.get("orientation") or e.get("preferred_orientation", "landscape"),
        }

    all_hits = [_brief(e) for e in fetched] + [_brief(e) for e in matched_local]
    cached_count = sum(1 for e in catalog if Path(cache_dir / f"{e['id']}.jpg").is_file())
    return {
        "ok": True,
        "query": raw_q,
        "search_query_en": query_en,
        "fetched_count": len(fetched),
        "matched_local_count": len(matched_local),
        "fetched": [_brief(e) for e in fetched],
        "matched_local": [_brief(e) for e in matched_local[:5]],
        "items": all_hits[:10],
        "cached_total": cached_count,
        "catalog_total": len(catalog),
    }


def sync_paintings_cache(
    cache_dir: Path,
    limit: int = 8,
    genre: str = "all",
    discover_new: bool = False,
    force_discover: bool = False,
    api_channels: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    批量拉取并缓存世界油画到本地 /data/paintings_cache/。
    - 默认补齐内置精选油画中尚未缓存的作品；
    - 当 force_discover=True（如点击「发现更多馆藏油画」或 NAS 每日定时拉新）时，
      直接向芝加哥/大都会博物馆开放 API 拉取全新 CC0 油画并自动生成中文导览；
    - 全程自动跳过用户已 dislike 删除的黑名单作品。
    """
    prefs = load_painting_preferences(cache_dir)
    disliked_ids = set(prefs["disliked_ids"])
    catalog = load_painting_catalog(cache_dir)
    genre_clean = str(genre or "all").strip().lower()

    downloaded: List[str] = []
    failed: List[Dict[str, str]] = []
    budget = max(1, min(25, int(limit or 8)))

    if not force_discover:
        targets = [
            e for e in catalog
            if not e.get("is_cached") and (genre_clean == "all" or e.get("genre") == genre_clean)
        ]
        for entry in targets[:budget]:
            path, err = ensure_painting_downloaded(entry, cache_dir=cache_dir)
            if path is not None:
                entry["is_cached"] = True
                downloaded.append(entry["id"])
            else:
                failed.append({"id": entry["id"], "title": entry.get("title_zh", ""), "error": err})

    discovered = 0
    if (discover_new or force_discover) and len(downloaded) < budget:
        remain = budget - len(downloaded)
        existing_ids = {str(e["id"]) for e in catalog}
        theme_q, theme_genre = random.choice(_DISCOVERY_THEMES)
        if genre_clean != "all":
            theme_genre = genre_clean
        page = random.randint(1, 20)
        new_aic = _search_aic_oil_paintings(
            query_en=theme_q,
            existing_ids=existing_ids,
            disliked_ids=disliked_ids,
            limit=remain,
            page=page,
            strict_oil=True,
            api_channels=api_channels,
            cache_dir=cache_dir,
            genre_hint=theme_genre,
        )
        for item in new_aic:
            catalog.append(item)
            downloaded.append(item["id"])
            discovered += 1

        # 若 AIC 当前页命中不足，补搜 Met Museum
        if discovered < remain:
            new_met = _search_met_oil_paintings(
                query_en=theme_q.replace("oil on canvas ", ""),
                existing_ids=existing_ids,
                disliked_ids=disliked_ids,
                limit=remain - discovered,
                api_channels=api_channels,
                cache_dir=cache_dir,
                genre_hint=theme_genre,
            )
            for item in new_met:
                catalog.append(item)
                downloaded.append(item["id"])
                discovered += 1

    _save_catalog_entries(cache_dir, catalog)
    if downloaded:
        prefs["last_auto_sync_date"] = dt.date.today().isoformat()
        save_painting_preferences(cache_dir, prefs)

    cached_count = sum(1 for e in catalog if Path(cache_dir / f"{e['id']}.jpg").is_file())
    return {
        "ok": True,
        "downloaded": len(downloaded),
        "discovered": discovered,
        "failed_count": len(failed),
        "failed": failed[:5],
        "cached_total": cached_count,
        "catalog_total": len(catalog),
        "liked_total": len(prefs["liked_ids"]),
        "disliked_total": len(prefs["disliked_ids"]),
    }


def painting_entry_to_render_item(entry: Dict[str, Any], local_path: Path) -> Dict[str, Any]:
    """将油画馆藏条目转为 render_e6_indexed 统一的渲染数据结构（带底部中文导览与画作/年代信息）。"""
    title = str(entry.get("title_zh") or "").strip()
    artist = str(entry.get("artist_zh") or "").strip()
    year = str(entry.get("year") or "").strip()
    museum = str(entry.get("museum_zh") or "").strip()
    desc = str(entry.get("description_zh") or "").strip()

    left_meta = f"{title} · {artist}" if (title and artist) else (title or artist)
    right_meta = f"{year} · {museum}" if (year and museum) else (museum or year)

    return {
        "photo_id": f"oil_{entry['id']}",
        "painting_id": str(entry["id"]),
        "is_painting": True,
        "liked": bool(entry.get("liked")),
        "path": str(local_path),
        "date": left_meta,         # 直接复用底部左栏（原日期位）展示「《画名》· 画家」
        "date_raw_label": left_meta,
        "md": "",
        "memory": 95.0,
        "side": desc,              # 底部主文案栏展示简短优雅的中文油画导览
        "city": right_meta,        # 底部右栏展示「年代 · 馆藏博物馆」
        "lat": None,
        "lon": None,
        "title_zh": title,
        "artist_zh": artist,
        "year": year,
        "museum_zh": museum,
        "genre": str(entry.get("genre") or ""),
    }


def pick_paintings_for_display(
    cache_dir: Path,
    count: int = 5,
    orientation: str = "landscape",
    genre: str = "all",
    exclude_ids: Optional[Sequence[str]] = None,
    rng: Optional[random.Random] = None,
    allow_download: bool = True,
) -> List[Dict[str, Any]]:
    """
    挑选最适合当前摆放方向（横屏优先横构图油画，竖屏优先竖构图油画）与流派的世界油画：
    - 已标记「喜欢 (liked)」的画作在同方向本地缓存中享有更高优先权重；
    - 自动跳过已 dislike 删除的作品与最近已看队列；
    - 自动按需拉取缓存并返回可供 render_e6_indexed 渲染的条目列表。
    """
    r = rng if rng is not None else random.Random()
    catalog = load_painting_catalog(cache_dir)
    genre_clean = str(genre or "all").strip().lower()
    exclude_set = {str(x).strip() for x in (exclude_ids or []) if str(x).strip()}

    pool = [e for e in catalog if genre_clean == "all" or e.get("genre") == genre_clean]
    if not pool:
        pool = list(catalog)

    # 排除最近刚看过的画作（支持 photo_id 与 painting_id 两种格式）
    fresh = [
        e for e in pool
        if e["id"] not in exclude_set and f"oil_{e['id']}" not in exclude_set
    ]
    if not fresh:
        fresh = list(pool)

    # 优先：1) 构图方向一致 + 已缓存（其中 liked 优先）；2) 同方向待下载；3) 其他方向已缓存；4) 其他方向待下载
    def _bucket_sort(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        same_liked = [e for e in entries if e.get("preferred_orientation") == orientation and e.get("is_cached") and e.get("liked")]
        same_cached = [e for e in entries if e.get("preferred_orientation") == orientation and e.get("is_cached") and not e.get("liked")]
        same_remote = [e for e in entries if e.get("preferred_orientation") == orientation and not e.get("is_cached")]
        other_liked = [e for e in entries if e.get("preferred_orientation") != orientation and e.get("is_cached") and e.get("liked")]
        other_cached = [e for e in entries if e.get("preferred_orientation") != orientation and e.get("is_cached") and not e.get("liked")]
        other_remote = [e for e in entries if e.get("preferred_orientation") != orientation and not e.get("is_cached")]
        for b in (same_liked, same_cached, same_remote, other_liked, other_cached, other_remote):
            r.shuffle(b)
        return same_liked + same_cached + same_remote + other_liked + other_cached + other_remote

    ordered = _bucket_sort(fresh)
    picked_items: List[Dict[str, Any]] = []
    catalog_dirty = False

    for entry in ordered:
        if len(picked_items) >= count:
            break
        local_file = cache_dir / f"{entry['id']}.jpg"
        if local_file.is_file() and local_file.stat().st_size > 2048:
            picked_items.append(painting_entry_to_render_item(entry, local_file))
        elif allow_download:
            p, _ = ensure_painting_downloaded(entry, cache_dir=cache_dir)
            if p is not None:
                entry["is_cached"] = True
                catalog_dirty = True
                picked_items.append(painting_entry_to_render_item(entry, p))

    if catalog_dirty:
        _save_catalog_entries(cache_dir, catalog)

    return picked_items


def get_paintings_status(cache_dir: Path) -> Dict[str, Any]:
    prefs = load_painting_preferences(cache_dir)
    catalog = load_painting_catalog(cache_dir)
    cached = [e for e in catalog if e.get("is_cached")]
    by_genre: Dict[str, int] = {}
    for e in catalog:
        g = str(e.get("genre") or "other")
        by_genre[g] = by_genre.get(g, 0) + 1
    return {
        "catalog_total": len(catalog),
        "cached_total": len(cached),
        "liked_total": len(prefs["liked_ids"]),
        "disliked_total": len(prefs["disliked_ids"]),
        "last_auto_sync_date": prefs.get("last_auto_sync_date", ""),
        "by_genre": by_genre,
        "sample_cached": [
            {
                "id": e["id"],
                "title_zh": e.get("title_zh", ""),
                "artist_zh": e.get("artist_zh", ""),
                "year": e.get("year", ""),
                "museum_zh": e.get("museum_zh", ""),
                "liked": bool(e.get("liked")),
                "orientation": e.get("orientation") or e.get("preferred_orientation", "landscape"),
            }
            for e in cached[:8]
        ],
    }


def _cli_main() -> int:
    """容器/NAS 定时任务入口（inktime-paintings-sync）：支持每日自动拉新油画与按名搜索拉取。"""
    import argparse

    parser = argparse.ArgumentParser(description="InkTime 世界油画馆藏同步与搜索工具（适配 NAS 每日 Cron）")
    sub = parser.add_subparsers(dest="cmd")

    p_sync = sub.add_parser("sync", help="拉取并缓存世界油画（支持每日自动发现新画）")
    p_sync.add_argument("--limit", type=int, default=3, help="本次拉取数量上限（默认 3）")
    p_sync.add_argument("--genre", default="all", help="流派筛选（默认 all）")
    p_sync.add_argument("--discover", action="store_true", help="直接从博物馆 API 发现并拉取全新油画")
    p_sync.add_argument("--cache-dir", default="", help="可选覆盖缓存目录")

    p_search = sub.add_parser("search", help="按中文或英文油画名/画家名搜索并拉取")
    p_search.add_argument("query", help="油画名称或画家名（如：星月夜 / 莫奈 睡莲）")
    p_search.add_argument("--limit", type=int, default=3, help="最多拉取几幅（默认 3）")
    p_search.add_argument("--cache-dir", default="", help="可选覆盖缓存目录")

    args = parser.parse_args()
    cmd = args.cmd or "sync"

    # 读取服务端 config.py 中的数据目录与 Gemini 渠道
    api_channels: Sequence[Dict[str, Any]] = ()
    default_cache = Path("./output").parent / "paintings_cache"
    try:
        import config as _cfg  # type: ignore

        out_dir = Path(getattr(_cfg, "BIN_OUTPUT_DIR", "./output")).resolve()
        default_cache = out_dir.parent / "paintings_cache"
        api_channels = getattr(_cfg, "API_CHANNELS", ()) or ()
    except Exception:
        pass

    cache_dir = Path(getattr(args, "cache_dir", "") or default_cache)

    if cmd == "search":
        res = search_and_fetch_paintings(
            cache_dir=cache_dir,
            query=args.query,
            limit=args.limit,
            api_channels=api_channels,
        )
    else:
        discover_flag = bool(getattr(args, "discover", True))
        limit_val = int(getattr(args, "limit", 3))
        genre_val = str(getattr(args, "genre", "all"))
        res = sync_paintings_cache(
            cache_dir=cache_dir,
            limit=limit_val,
            genre=genre_val,
            discover_new=discover_flag,
            force_discover=discover_flag,
            api_channels=api_channels,
        )

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(_cli_main())

