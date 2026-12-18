#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

from pathlib import Path
from flask import Flask, abort, jsonify, send_file, Response, request, redirect
import mimetypes
import sqlite3
import json
import html
import threading
import config as cfg
from io import BytesIO
from analyze_task_manager import AnalyzeTaskManager
from device_telemetry_store import DEVICE_DASHBOARD_HTML, DeviceTelemetryStore, MAX_REPORT_BYTES
from legacy import render_daily_photo as rdp
import render_daily_photo_73e as rdp73e

ROOT_DIR = Path(__file__).resolve().parent

# --- config ---
DOWNLOAD_KEY = str(getattr(cfg, "DOWNLOAD_KEY", "") or "").strip()
if not DOWNLOAD_KEY:
    raise SystemExit("config.py 里没有配置 DOWNLOAD_KEY")

DB_PATH = Path(str(getattr(cfg, "DB_PATH", "./photos.db") or "./photos.db")).expanduser()
if not DB_PATH.is_absolute():
    DB_PATH = (ROOT_DIR / DB_PATH).resolve()

IMAGE_DIR = Path(str(getattr(cfg, "IMAGE_DIR", "") or "")).expanduser()
if not IMAGE_DIR.is_absolute():
    IMAGE_DIR = (ROOT_DIR / IMAGE_DIR).resolve()

BIN_OUTPUT_DIR = Path(str(getattr(cfg, "BIN_OUTPUT_DIR", "./output") or "./output")).expanduser()
if not BIN_OUTPUT_DIR.is_absolute():
    BIN_OUTPUT_DIR = (ROOT_DIR / BIN_OUTPUT_DIR).resolve()
BIN_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

FLASK_HOST = str(getattr(cfg, "FLASK_HOST", "0.0.0.0") or "0.0.0.0")
FLASK_PORT = int(getattr(cfg, "FLASK_PORT", 8765) or 8765)

# 是否开启照片库 WebUI（跑通后建议关闭，只保留 ESP32 下载接口）
ENABLE_REVIEW_WEBUI = bool(getattr(cfg, "ENABLE_REVIEW_WEBUI", True))

DAILY_PHOTO_QUANTITY = int(getattr(cfg, "DAILY_PHOTO_QUANTITY", 5) or 5)
if DAILY_PHOTO_QUANTITY < 1:
    DAILY_PHOTO_QUANTITY = 1


# review 分页：每页 100 张
REVIEW_PAGE_SIZE = 100

# /review 日期筛选的可用 MM-DD 列表缓存（避免每次都扫全库）
_MD_CACHE: dict[str, object] = {"md_list": [], "built_at": 0.0}
_MD_CACHE_TTL_SEC = 300.0  # 5 分钟

def _load_all_md_list() -> list[str]:
    """从全库提取所有存在的 MM-DD（去重、排序）。用于前端“随机一天”。"""
    if not DB_PATH.exists():
        return []

    # 简单 TTL 缓存
    import time
    now = time.time()
    try:
        built_at = float(_MD_CACHE.get("built_at") or 0.0)
    except Exception:
        built_at = 0.0
    if (now - built_at) < _MD_CACHE_TTL_SEC:
        cached = _MD_CACHE.get("md_list")
        if isinstance(cached, list):
            return [str(x) for x in cached]

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    rows = c.execute("SELECT exif_json FROM photo_scores").fetchall()
    conn.close()

    s: set[str] = set()
    for (exif_json,) in rows:
        d = extract_date_from_exif(exif_json)
        if d and len(d) >= 10:
            md = d[5:10]
            if len(md) == 5 and md[2] == "-":
                s.add(md)

    md_list = sorted(s)
    _MD_CACHE["md_list"] = md_list
    _MD_CACHE["built_at"] = now
    return md_list

app = Flask(__name__)
def _require_webui_enabled() -> None:
    if not ENABLE_REVIEW_WEBUI:
        abort(404)


def _safe_join(base: Path, rel: str) -> Path:
    """防目录穿越：只允许 base 下的相对路径"""
    p = (base / rel).resolve()
    if not str(p).startswith(str(base.resolve())):
        raise ValueError("path traversal blocked")
    return p


def _send_static_file(p: Path) -> Response:
    if not p.exists() or not p.is_file():
        abort(404)

    if p.suffix.lower() == ".bin":
        return send_file(p, mimetype="application/octet-stream", as_attachment=False)

    mt, _ = mimetypes.guess_type(str(p))
    if mt:
        return send_file(p, mimetype=mt, as_attachment=False)
    return send_file(p, as_attachment=False)


def _make_image_url(path_str: str) -> str:
    """
    把数据库里的本地图片路径转换成 HTTP 可访问的 /images/... 路径。
    要求图片在 IMAGE_DIR 目录下；不在则返回空，避免 file:// 污染与 canvas 跨域。
    """
    try:
        p = Path(path_str).expanduser().resolve()
        rel = p.relative_to(IMAGE_DIR.resolve())
        return "/images/" + str(rel).replace("\\", "/")
    except Exception:
        return ""


# --------------------------
# DB helpers
# --------------------------


def load_rows(page: int = 1, page_size: int = REVIEW_PAGE_SIZE, md: str = "", sort: str = "memory"):
    """分页读取 review 数据。支持按 MM-DD 过滤与排序。返回 (rows, total_count)."""
    if not DB_PATH.exists():
        raise SystemExit(f"找不到数据库文件: {DB_PATH}")

    if page < 1:
        page = 1
    if page_size < 1:
        page_size = REVIEW_PAGE_SIZE

    offset = (page - 1) * page_size

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    # 从 exif_json 里提取 datetime，再拼 MM-DD
    # 期望格式："YYYY:MM:DD HH:MM:SS"（extract_date_from_exif 也按这个假设）
    dt_expr = "json_extract(exif_json, '$.datetime')"
    md_expr = f"(substr({dt_expr}, 6, 2) || '-' || substr({dt_expr}, 9, 2))"

    where_sql = ""
    params: list[object] = []

    md = (md or "").strip()
    if md and len(md) == 5 and md[2] == "-":
        where_sql = f"WHERE {dt_expr} IS NOT NULL AND {md_expr} = ?"
        params.append(md)

    # total_count 也要跟随过滤
    if where_sql:
        total_count = c.execute(f"SELECT COUNT(1) FROM photo_scores {where_sql}", params).fetchone()[0]
    else:
        total_count = c.execute("SELECT COUNT(1) FROM photo_scores").fetchone()[0]

    # 排序
    sort = (sort or "memory").strip()
    if sort == "beauty":
        order_sql = "ORDER BY COALESCE(beauty_score, -1) DESC, COALESCE(memory_score, -1) DESC, path"
    elif sort == "time_new":
        # 直接按 datetime 字符串排序（固定格式下可按字典序比较）；NULL 放最后
        order_sql = f"ORDER BY ({dt_expr} IS NULL) ASC, {dt_expr} DESC, path"
    elif sort == "time_old":
        order_sql = f"ORDER BY ({dt_expr} IS NULL) ASC, {dt_expr} ASC, path"
    else:
        # 默认 memory
        order_sql = "ORDER BY COALESCE(memory_score, -1) DESC, COALESCE(beauty_score, -1) DESC, path"

    base_sql = f"""
        SELECT path,
               caption,
               type,
               memory_score,
               beauty_score,
               reason,
               exif_json,
               width,
               height,
               orientation,
               used_at,
               side_caption
        FROM photo_scores
        {where_sql}
        {order_sql}
        LIMIT ? OFFSET ?
    """

    q_params = list(params) + [page_size, offset]
    rows = c.execute(base_sql, q_params).fetchall()

    conn.close()
    return rows, int(total_count)


def load_sim_rows():
    if not DB_PATH.exists():
        raise SystemExit(f"找不到数据库文件: {DB_PATH}")

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    rows = c.execute(
        """
        SELECT path,
               caption,
               type,
               memory_score,
               beauty_score,
               reason,
               side_caption,
               exif_json,
               width,
               height,
               orientation,
               used_at,
               exif_gps_lat,
               exif_gps_lon,
               exif_city
        FROM photo_scores
        """
    ).fetchall()

    conn.close()
    return rows


# 新增：只加载指定日期集合的照片，加速 /sim
def load_sim_rows_for_dates(dates: list[str]):
    """只加载指定日期（YYYY-MM-DD）集合内的照片，用于 /sim 加速。"""
    if not dates:
        return []
    if not DB_PATH.exists():
        raise SystemExit(f"找不到数据库文件: {DB_PATH}")

    # 过滤掉不合法日期字符串，避免 SQL 注入（虽然我们用参数化，但也别喂垃圾）
    safe_dates = []
    for d in dates:
        d = (d or "").strip()
        if len(d) == 10 and d[4] == "-" and d[7] == "-":
            safe_dates.append(d)
    if not safe_dates:
        return []

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    dt_expr = "json_extract(exif_json, '$.datetime')"
    # exif datetime 形如 YYYY:MM:DD HH:MM:SS，取前 10 位并把 : 替换成 - -> YYYY-MM-DD
    date_expr = f"replace(substr({dt_expr}, 1, 10), ':', '-')"

    placeholders = ",".join(["?"] * len(safe_dates))
    sql = f"""
        SELECT path,
               caption,
               type,
               memory_score,
               beauty_score,
               reason,
               side_caption,
               exif_json,
               width,
               height,
               orientation,
               used_at,
               exif_gps_lat,
               exif_gps_lon,
               exif_city
        FROM photo_scores
        WHERE {dt_expr} IS NOT NULL
          AND {date_expr} IN ({placeholders})
    """

    rows = c.execute(sql, tuple(safe_dates)).fetchall()
    conn.close()
    return rows

def get_photo_meta_by_path(abs_path: str):
    """
    从 DB 找到渲染需要的字段：date/side/lat/lon/city。
    abs_path 必须是数据库里 photo_scores.path 的原值（通常是绝对路径）。
    """
    if not DB_PATH.exists():
        return None

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    row = c.execute(
        """
        SELECT path,
               exif_json,
               side_caption,
               memory_score,
               exif_gps_lat,
               exif_gps_lon,
               exif_city
        FROM photo_scores
        WHERE path = ?
        LIMIT 1
        """,
        (abs_path,),
    ).fetchone()
    conn.close()

    if not row:
        return None

    path, exif_json, side_caption, memory_score, gps_lat, gps_lon, exif_city = row
    date_str = extract_date_from_exif(exif_json)
    if not date_str:
        return None

    return {
        "path": str(path),
        "date": date_str,
        "side": side_caption or "",
        "memory": float(memory_score) if memory_score is not None else None,
        "lat": gps_lat,
        "lon": gps_lon,
        "city": exif_city or "",
    }

def summarize_exif(exif_json: str | None) -> str:
    if not exif_json:
        return ""

    try:
        data = json.loads(exif_json)
    except Exception:
        return ""

    dtv = data.get("datetime")
    make = data.get("make")
    model = data.get("model")
    iso = data.get("iso")
    exp = data.get("exposure_time")
    fnum = data.get("f_number")
    fl = data.get("focal_length")
    lat = data.get("gps_lat")
    lon = data.get("gps_lon")

    parts = []
    if dtv:
        parts.append(f"时间: {dtv}")
    if make or model:
        cam = f"{make or ''} {model or ''}".strip()
        if cam:
            parts.append(f"设备: {cam}")
    exp_parts = []
    if iso:
        exp_parts.append(f"ISO {iso}")
    if exp:
        exp_parts.append(f"快门 {exp}")
    if fnum:
        exp_parts.append(f"光圈 {fnum}")
    if fl:
        exp_parts.append(f"焦距 {fl}")
    if exp_parts:
        parts.append(" / ".join(exp_parts))
    if lat is not None and lon is not None:
        try:
            parts.append(f"GPS: {float(lat):.5f}, {float(lon):.5f}")
        except Exception:
            parts.append(f"GPS: {lat}, {lon}")

    return "；".join(str(p) for p in parts if p)


def extract_date_from_exif(exif_json: str | None) -> str:
    if not exif_json:
        return ""
    try:
        data = json.loads(exif_json)
    except Exception:
        return ""
    dtv = data.get("datetime")
    if not dtv:
        return ""
    try:
        date_part = str(dtv).split()[0]  # "2018:03:18"
        parts = date_part.replace(":", "-").split("-")
        if len(parts) >= 3:
            return f"{parts[0]}-{parts[1]}-{parts[2]}"
    except Exception:
        return ""
    return ""


# --------------------------
# HTML builders
# --------------------------

def build_html(rows, page: int, page_size: int, total_count: int):
    items_html = []

    for path, caption, ptype, m_score, b_score, reason, exif_json, width, height, orientation, used_at, side_caption in rows:
        safe_caption = html.escape(caption or "").replace("\n", "<br>")
        safe_side = html.escape(side_caption or "").replace("\n", "<br>")
        safe_type = html.escape(ptype or "")
        safe_reason = html.escape(reason or "")
        exif_summary = summarize_exif(exif_json)
        safe_exif = html.escape(exif_summary or "")

        date_str = extract_date_from_exif(exif_json)
        safe_date = html.escape(date_str or "")

        md_str = ""
        if date_str and len(date_str) >= 10:
            md_str = date_str[5:10]
        safe_md = html.escape(md_str or "")

        res_str = ""
        if width and height:
            try:
                res_str = f"{int(width)} x {int(height)}"
            except Exception:
                res_str = f"{width} x {height}"
        orient_str = orientation or ""
        used_str = used_at or ""

        img_uri = _make_image_url(str(path))
        if not img_uri:
            continue

        score_html = ""
        if m_score is not None or b_score is not None:
            parts = []
            if m_score is not None:
                parts.append(f"回忆度: {m_score:.1f}")
            if b_score is not None:
                parts.append(f"美观度: {b_score:.1f}")
            score_line = " / ".join(parts)
            score_html = f'<div class="score">{score_line}</div>'

        type_html = f'<div class="type">类型: {safe_type}</div>' if safe_type else ""
        exif_html = f'<div class="exif">{safe_exif}</div>' if safe_exif else ""
        reason_html = f'<div class="reason">理由: {safe_reason}</div>' if safe_reason else ""

        items_html.append(f"""
        <div class="item"
             data-date="{safe_date}"
             data-md="{safe_md}"
             data-memory="{m_score if m_score is not None else ''}"
             data-beauty="{b_score if b_score is not None else ''}">
            <div class="img-wrap">
                <a class="img-link" href="/sim?img={html.escape(img_uri)}" title="打开该照片的模拟器" onclick="window.stop();">
                    <img src="{img_uri}" loading="lazy">
                </a>
            </div>
            {f'<div class="side-under">{safe_side}</div>' if safe_side else ''}
            <div class="meta">
                <div class="path">{html.escape(str(path))}</div>
                {type_html}
                {score_html}
                {reason_html}
                {exif_html}
                <div class="extra">
                    {f"拍摄日期: {safe_date}" if safe_date else ""}
                    {(" · 分辨率: " + html.escape(res_str)) if res_str else ""}
                    {(" · 方向: " + html.escape(orient_str)) if orient_str else ""}
                    {(" · 已上屏: " + html.escape(used_str)) if used_str else ""}
                </div>
                <div class="caption">{safe_caption}</div>
            </div>
        </div>
        """)

    items_str = "\n".join(items_html)
    total_pages = (total_count + page_size - 1) // page_size

    # 从请求参数回填（用于显示）
    md_q = (request.args.get("md", "") or "").strip()
    sort_q = (request.args.get("sort", "") or "memory").strip() or "memory"
    md_hint = f" · 筛选日期 {html.escape(md_q)}" if (md_q and len(md_q) == 5) else ""

    html_str = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <title>InkTime照片数据库</title>
  <style>
    :root{{
      --bg: #0b0c10;
      --panel: rgba(255,255,255,0.06);
      --card: rgba(255,255,255,0.10);
      --card2: rgba(255,255,255,0.08);
      --text: rgba(255,255,255,0.92);
      --muted: rgba(255,255,255,0.62);
      --muted2: rgba(255,255,255,0.48);
      --line: rgba(255,255,255,0.14);
      --accent: #8ab4ff;
      --accent2:#9cffd6;
      --shadow: 0 18px 60px rgba(0,0,0,0.45);
      --shadow2: 0 10px 28px rgba(0,0,0,0.35);
      --radius: 14px;
    }}
    body{{
      margin:0;
      padding:0;
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", system-ui, sans-serif;
      background: radial-gradient(1200px 800px at 20% 0%, rgba(138,180,255,0.18), transparent 45%),
                  radial-gradient(900px 700px at 90% 20%, rgba(156,255,214,0.14), transparent 55%),
                  linear-gradient(180deg, #07080b 0%, #0b0c10 40%, #0b0c10 100%);
      color: var(--text);
    }}
    .container{{
      max-width: 1320px;
      margin: 26px auto 60px;
      padding: 0 18px;
    }}
    h1{{
      font-size: 22px;
      margin: 0 0 8px;
      letter-spacing: 0.2px;
    }}
    .subtitle{{
      font-size: 13px;
      color: var(--muted);
      margin: 0 0 14px;
      line-height: 1.35;
    }}

    .controls{{
      display:flex;
      flex-wrap:wrap;
      gap: 10px;
      align-items:center;
      margin: 12px 0 14px;
      font-size: 13px;
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: var(--radius);
      padding: 10px 12px;
      box-shadow: var(--shadow2);
      backdrop-filter: blur(10px);
    }}
    .controls label{{
      display:inline-flex;
      align-items:center;
      gap: 8px;
      color: var(--muted);
      white-space: nowrap;
    }}
    .controls select{{
      padding: 7px 10px;
      font-size: 13px;
      color: var(--text);
      background: rgba(255,255,255,0.08);
      border: 1px solid rgba(255,255,255,0.16);
      border-radius: 10px;
      outline: none;
    }}
    .controls select:focus{{
      border-color: rgba(138,180,255,0.7);
      box-shadow: 0 0 0 3px rgba(138,180,255,0.16);
    }}
    .controls button{{
      padding: 7px 12px;
      font-size: 13px;
      cursor: pointer;
      color: var(--text);
      background: rgba(255,255,255,0.10);
      border: 1px solid rgba(255,255,255,0.16);
      border-radius: 10px;
      transition: transform .08s ease, background .15s ease, border-color .15s ease, opacity .15s ease;
    }}
    .controls button:hover{{
      background: rgba(255,255,255,0.14);
      border-color: rgba(255,255,255,0.26);
    }}
    .controls button:active{{
      transform: translateY(1px);
    }}
    .controls button:disabled{{
      opacity: 0.45;
      cursor: not-allowed;
    }}
    .controls.pager{{
      background: rgba(255,255,255,0.05);
    }}

    .status{{
      font-size: 12px;
      color: var(--muted);
      margin: 8px 0 12px;
    }}

    .grid{{
      display:grid;
      grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
      gap: 16px;
    }}
    .item{{
      background: linear-gradient(180deg, var(--card) 0%, var(--card2) 100%);
      border: 1px solid rgba(255,255,255,0.14);
      border-radius: var(--radius);
      overflow: hidden;
      box-shadow: var(--shadow2);
      display:flex;
      flex-direction:column;
      transition: transform .12s ease, border-color .15s ease, box-shadow .15s ease;
    }}
    .item:hover{{
      transform: translateY(-2px);
      border-color: rgba(138,180,255,0.38);
      box-shadow: var(--shadow);
    }}

    .img-wrap{{
      width:100%;
      background: rgba(0,0,0,0.55);
      display:flex;
      align-items:center;
      justify-content:center;
      max-height: 260px;
      overflow:hidden;
    }}
    .img-wrap img{{
      width:100%;
      height:auto;
      display:block;
      object-fit: cover;
      filter: saturate(1.04) contrast(1.02);
    }}
    .img-link{{ display:block; width:100%; }}
    .img-link:link, .img-link:visited{{ text-decoration:none; }}

    .side-under{{
      padding: 10px 12px 0;
      font-size: 12px;
      color: var(--text);
      line-height: 1.45;
      word-break: break-word;
      opacity: 0.92;
    }}

    .meta{{
      padding: 10px 12px 12px;
      font-size: 13px;
      color: var(--text);
    }}
    .path{{
      font-size: 11px;
      color: var(--muted2);
      margin-bottom: 6px;
      word-break: break-all;
    }}
    .type{{
      font-size: 12px;
      color: var(--muted);
      margin-bottom: 4px;
    }}
    .score{{
      font-size: 13px;
      font-weight: 650;
      margin-bottom: 6px;
      color: var(--accent2);
    }}
    .reason{{
      font-size: 12px;
      color: var(--muted);
      margin-bottom: 6px;
      line-height: 1.45;
    }}
    .exif{{
      font-size: 11px;
      color: var(--muted2);
      margin-bottom: 8px;
      line-height: 1.45;
    }}
    .extra{{
      font-size: 11px;
      color: var(--muted2);
      margin-bottom: 8px;
      line-height: 1.45;
    }}
    .caption{{
      margin-top: 6px;
      font-size: 13px;
      line-height: 1.55;
      color: var(--text);
    }}

    @media (max-width: 560px){{
      .container{{ padding: 0 14px; }}
      .grid{{ grid-template-columns: 1fr; }}
      .controls{{ gap: 8px; }}
    }}
  </style>
</head>
<body>
  <div class="container">
    <h1>InkTime照片数据库</h1>
    <div class="subtitle">
      数据库：{html.escape(str(DB_PATH))}{md_hint} · 当前页 {page} · 本页 {len(rows)} 张 · 总计 {total_count} 张（每页 {page_size} 张）
    </div>

    <div class="controls">
      <label>
        月份：
        <select id="monthFilter">
          <option value="">全部</option>
          <option value="01">1 月</option><option value="02">2 月</option><option value="03">3 月</option>
          <option value="04">4 月</option><option value="05">5 月</option><option value="06">6 月</option>
          <option value="07">7 月</option><option value="08">8 月</option><option value="09">9 月</option>
          <option value="10">10 月</option><option value="11">11 月</option><option value="12">12 月</option>
        </select>
      </label>
      <label>
        日期：
        <select id="dayFilter">
          <option value="">全部</option>
          {''.join([f'<option value="{i:02d}">{i} 日</option>' for i in range(1, 32)])}
        </select>
      </label>
      <label>
        排序：
        <select id="sortBy">
          <option value="memory">按回忆度</option>
          <option value="beauty">按美观度</option>
          <option value="time_new">按时间（新→旧）</option>
          <option value="time_old">按时间（旧→新）</option>
        </select>
      </label>
      <button type="button" id="randomDateBtn">随机一天</button>
      <button type="button" id="homeBtn">回到首页</button>
    </div>

    <div class="controls pager" style="justify-content: space-between;">
      <div>
        <button type="button" id="prevPageBtn">上一页</button>
        <button type="button" id="nextPageBtn">下一页</button>
      </div>
      <div class="subtitle" style="margin:0;">第 <span id="pageNum">{page}</span> 页 / 共 <span id="pageTotal">{total_pages}</span> 页</div>
    </div>

    <div class="status" id="statusLine"></div>

    <div class="grid">
      {items_str}
    </div>

    <div class="controls pager" style="justify-content: space-between; margin-top: 18px;">
      <div>
        <button type="button" id="prevPageBtnBottom">上一页</button>
        <button type="button" id="nextPageBtnBottom">下一页</button>
      </div>
      <div class="subtitle" style="margin:0;">第 <span>{page}</span> 页 / 共 <span>{total_pages}</span> 页</div>
    </div>
  </div>

  <script>
    document.addEventListener('DOMContentLoaded', function () {{
      const monthSelect = document.getElementById('monthFilter');
      const daySelect = document.getElementById('dayFilter');
      const sortSelect = document.getElementById('sortBy');
      const statusLine = document.getElementById('statusLine');
      const randomBtn = document.getElementById('randomDateBtn');
      const homeBtn = document.getElementById('homeBtn');

      const currentPage = {page};
      const totalPages = {total_pages};
      const prevBtn = document.getElementById('prevPageBtn');
      const nextBtn = document.getElementById('nextPageBtn');
      const prevBtnBottom = document.getElementById('prevPageBtnBottom');
      const nextBtnBottom = document.getElementById('nextPageBtnBottom');

      // 任何跳转前先中断当前页面的图片/资源加载，避免请求排队导致“点击无响应”
      function navigateTo(urlStr) {{
        try {{
          window.stop();
        }} catch (e) {{
          // ignore
        }}
        window.location.href = urlStr;
      }}

      function getParams() {{
        const url = new URL(window.location.href);
        const md = (url.searchParams.get('md') || '').trim();
        const sort = (url.searchParams.get('sort') || '').trim() || 'memory';
        const page = parseInt(url.searchParams.get('page') || '1', 10) || 1;
        return {{ url, md, sort, page }};
      }}

      function setSelectsFromUrl() {{
        const p = getParams();
        // sort
        if (sortSelect) sortSelect.value = p.sort;
        // md -> month/day
        if (p.md && p.md.length === 5 && p.md.indexOf('-') === 2) {{
          const parts = p.md.split('-');
          if (parts.length === 2) {{
            if (monthSelect) monthSelect.value = parts[0];
            if (daySelect) daySelect.value = parts[1];
          }}
          if (statusLine) statusLine.textContent = '当前筛选：' + p.md + '（全库）';
        }} else {{
          if (monthSelect) monthSelect.value = '';
          if (daySelect) daySelect.value = '';
          if (statusLine) statusLine.textContent = '';
        }}
      }}

      function buildReviewUrl(md, sort, page) {{
        const url = new URL(window.location.href);
        url.pathname = '/review';
        if (md && md.length === 5 && md.indexOf('-') === 2) url.searchParams.set('md', md);
        else url.searchParams.delete('md');
        if (sort) url.searchParams.set('sort', sort);
        else url.searchParams.delete('sort');
        url.searchParams.set('page', String(page || 1));
        return url.toString();
      }}

      function goPage(p) {{
        const params = getParams();
        navigateTo(buildReviewUrl(params.md, params.sort, p));
      }}

      function goHome() {{
        const params = getParams();
        navigateTo(buildReviewUrl('', params.sort || 'memory', 1));
      }}

      async function pickRandomDate() {{
        // 从后端拿“真实存在的日期集合”，前端随机一个，然后让后端按 md 过滤
        try {{
          // 先停止当前页面的图片加载，释放连接
          try {{ window.stop(); }} catch (e) {{}}
          const resp = await fetch('/api/md_list');
          if (!resp.ok) throw new Error('HTTP ' + resp.status);
          const data = await resp.json();
          const arr = Array.isArray(data) ? data : (Array.isArray(data.md_list) ? data.md_list : []);
          if (!arr.length) {{
            if (statusLine) statusLine.textContent = '全库没有任何可用日期（exif datetime 缺失）。';
            return;
          }}
          const idx = Math.floor(Math.random() * arr.length);
          const md = String(arr[idx] || '').trim();
          const params = getParams();
          navigateTo(buildReviewUrl(md, params.sort || 'memory', 1));
        }} catch (e) {{
          if (statusLine) statusLine.textContent = '随机失败：' + e;
        }}
      }}

      function onMonthDayChange() {{
        const mVal = (monthSelect && monthSelect.value) ? monthSelect.value : '';
        const dVal = (daySelect && daySelect.value) ? daySelect.value : '';
        const sortBy = (sortSelect && sortSelect.value) ? sortSelect.value : 'memory';

        if (!mVal && !dVal) {{
          navigateTo(buildReviewUrl('', sortBy, 1));
          return;
        }}
        if (mVal && dVal) {{
          const md = mVal + '-' + dVal;
          navigateTo(buildReviewUrl(md, sortBy, 1));
          return;
        }}
        // 只选了一个，不跳转，避免生成无意义的 md
      }}

      function onSortChange() {{
        const params = getParams();
        const sortBy = (sortSelect && sortSelect.value) ? sortSelect.value : 'memory';
        navigateTo(buildReviewUrl(params.md, sortBy, 1));
      }}

      // 分页按钮
      if (prevBtn) {{
        prevBtn.disabled = currentPage <= 1;
        prevBtn.addEventListener('click', () => goPage(Math.max(1, currentPage - 1)));
      }}
      if (nextBtn) {{
        nextBtn.disabled = currentPage >= totalPages;
        nextBtn.addEventListener('click', () => goPage(Math.min(totalPages, currentPage + 1)));
      }}
      if (prevBtnBottom) {{
        prevBtnBottom.disabled = currentPage <= 1;
        prevBtnBottom.addEventListener('click', () => goPage(Math.max(1, currentPage - 1)));
      }}
      if (nextBtnBottom) {{
        nextBtnBottom.disabled = currentPage >= totalPages;
        nextBtnBottom.addEventListener('click', () => goPage(Math.min(totalPages, currentPage + 1)));
      }}

      if (monthSelect) monthSelect.addEventListener('change', onMonthDayChange);
      if (daySelect) daySelect.addEventListener('change', onMonthDayChange);
      if (sortSelect) sortSelect.addEventListener('change', onSortChange);
      if (randomBtn) randomBtn.addEventListener('click', pickRandomDate);
      if (homeBtn) homeBtn.addEventListener('click', goHome);

      // 兜底：用户在图片疯狂加载时点击任何链接/按钮，先 stop()，避免导航请求排队
      document.addEventListener('click', function (ev) {{
        const t = ev.target;
        if (!t) return;
        const a = t.closest ? t.closest('a') : null;
        const btn = t.closest ? t.closest('button') : null;
        // 只要是链接或按钮点击，就先中断当前加载
        if (a || btn) {{
          try {{ window.stop(); }} catch (e) {{}}
        }}
      }}, true);

      setSelectsFromUrl();
    }});
  </script>
</body>
</html>
"""
    return html_str


def build_simulator_html(sim_rows, selected_img: str = ""):
    # 空数据时不要做任何无意义的循环，避免前端 JS 大对象
    if not sim_rows:
        sim_rows = []
    items = []

    def _parse_tags(ptype_val) -> list[str]:
        """把 DB 的 type 字段解析成 tag 数组。
        兼容三种常见存储：
        - JSON 数组：   ["人物","日常"]
        - 伪数组文本：  [人物, 日常] / [人物，日常]
        - 普通字符串：  人物,日常 / 人物
        注意：这里是容错解析，目的是不让 /sim 因坏数据 500。
        """
        if ptype_val is None:
            return []
        s = str(ptype_val).strip()
        if not s:
            return []

        # 1) 先尝试严格 JSON
        if s.startswith("[") and s.endswith("]"):
            try:
                arr = json.loads(s)
                if isinstance(arr, list):
                    out = []
                    for x in arr:
                        t = str(x).strip()
                        if t:
                            out.append(t)
                    return out
            except Exception:
                # JSON 不合法：继续走容错
                pass

        # 2) 容错：去掉最外层 [] 以及引号，然后按逗号/中文逗号切
        if s.startswith("[") and s.endswith("]"):
            s = s[1:-1].strip()

        # 去掉可能出现的引号
        s = s.replace('"', '').replace("'", "")

        parts = [p.strip() for p in s.replace('，', ',').split(',')]
        out = [p for p in parts if p]
        return out
    for (
        path,
        caption,
        ptype,
        memory_score,
        beauty_score,
        reason,
        side_caption,
        exif_json,
        width,
        height,
        orientation,
        used_at,
        gps_lat,
        gps_lon,
        exif_city,
    ) in sim_rows:
        date_str = extract_date_from_exif(exif_json)
        if not date_str:
            continue
        img_uri = _make_image_url(str(path))
        if not img_uri:
            continue

        # tags: 保证为数组，优先解析 JSON/容错
        type_value = _parse_tags(ptype)

        items.append({
            "path": img_uri,
            "date": date_str,
            "memory": float(memory_score) if memory_score is not None else None,
            "beauty": float(beauty_score) if beauty_score is not None else None,
            "city": exif_city or "",
            "lat": gps_lat,
            "lon": gps_lon,
            "side": side_caption or "",
            "caption": caption or "",
            "type": type_value,
            "reason": reason or "",
            "exif_json": exif_json or "",
            "exif_summary": summarize_exif(exif_json) if exif_json else "",
            "width": width if width is not None else "",
            "height": height if height is not None else "",
            "orientation": orientation or "",
            "used_at": used_at or "",
        })

    data_json = json.dumps(items, ensure_ascii=False).replace("</", "<\\/") if items else "[]"
    selected_json = json.dumps(selected_img or "", ensure_ascii=False).replace("</", "<\\/")

    html_str = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <title>墨水屏渲染效果预览</title>
  <style>
    :root {{
      --bg: #0b0c10;
      --panel: rgba(255,255,255,0.06);
      --line: rgba(255,255,255,0.14);
      --text: rgba(255,255,255,0.92);
      --muted: rgba(255,255,255,0.62);
      --muted2: rgba(255,255,255,0.48);
      --accent: #8ab4ff;
      --accent2: #9cffd6;
      --shadow: 0 18px 60px rgba(0,0,0,0.45);
      --shadow2: 0 10px 28px rgba(0,0,0,0.35);
      --radius: 14px;
    }}
    body {{
      margin:0; padding:0;
      font-family:-apple-system,BlinkMacSystemFont,system-ui,sans-serif;
      background: radial-gradient(1200px 800px at 20% 0%, rgba(138,180,255,0.18), transparent 45%),
                  radial-gradient(900px 700px at 90% 20%, rgba(156,255,214,0.14), transparent 55%),
                  linear-gradient(180deg, #07080b 0%, #0b0c10 40%, #0b0c10 100%);
      color: var(--text);
    }}
    .container {{
      max-width: 1120px;
      margin: 22px auto 42px;
      padding: 0 16px;
    }}
    a.back {{
      display:inline-block;
      margin-bottom: 10px;
      color: var(--accent);
      text-decoration: none;
    }}
    h1 {{
      font-size: 22px;
      margin: 0 0 8px;
      letter-spacing: 0.2px;
    }}
    .subtitle {{
      font-size: 13px;
      color: var(--muted);
      margin-bottom: 14px;
      line-height: 1.45;
    }}
    .controls {{
      display:flex;
      align-items:center;
      gap: 10px;
      margin-bottom: 14px;
      font-size: 13px;
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: var(--radius);
      padding: 10px 12px;
      box-shadow: var(--shadow2);
      backdrop-filter: blur(10px);
    }}
    .controls button {{
      padding: 7px 12px;
      font-size: 13px;
      cursor: pointer;
      color: var(--text);
      background: rgba(255,255,255,0.10);
      border: 1px solid rgba(255,255,255,0.16);
      border-radius: 10px;
      transition: transform .08s ease, background .15s ease, border-color .15s ease, opacity .15s ease;
    }}
    .controls button:hover {{
      background: rgba(255,255,255,0.14);
      border-color: rgba(255,255,255,0.26);
    }}
    .controls button:active {{
      transform: translateY(1px);
    }}

    .status {{
      font-size: 12px;
      color: var(--muted);
      margin: 6px 0 10px;
      min-height: 16px;
    }}

    .preview-wrap {{
      display:flex;
      flex-wrap:wrap;
      gap: 16px;
      align-items: flex-start;
    }}
    .canvas-box {{
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: var(--radius);
      padding: 10px;
      box-shadow: var(--shadow2);
      backdrop-filter: blur(10px);
    }}
    .canvas-box h2 {{
      font-size: 13px;
      margin: 0 0 8px;
      color: rgba(255,255,255,0.78);
    }}
    #previewCanvas {{
      display:block;
      background:#fff;
      border: 1px solid rgba(255,255,255,0.18);
      border-radius: 10px;
    }}

    .meta-box {{
      flex: 1;
      min-width: 320px;
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: var(--radius);
      padding: 12px;
      box-shadow: var(--shadow2);
      backdrop-filter: blur(10px);
      font-size: 16px;
      line-height: 1.75;
    }}
    .meta-title {{
      font-size: 13px;
      color: rgba(255,255,255,0.78);
      margin: 0 0 10px;
    }}
    .kpi {{
      display:grid;
      grid-template-columns: 1fr 1fr;
      gap: 10px;
      margin-bottom: 12px;
      padding-bottom: 10px;
      border-bottom: 1px solid rgba(255,255,255,0.10);
    }}
    .kpi .cell {{
      background: rgba(255,255,255,0.06);
      border: 1px solid rgba(255,255,255,0.10);
      border-radius: 12px;
      padding: 10px;
    }}
    .kpi .label {{
      font-size: 11px;
      color: var(--muted2);
      margin-bottom: 4px;
    }}
    .kpi .value {{
      font-size: 16px;
      font-weight: 700;
      color: var(--text);
      line-height: 1.2;
      word-break: break-word;
    }}
    .kpi .value.accent {{
      color: var(--accent2);
    }}

    .field {{
      display:flex;
      gap: 10px;
      margin-bottom: 8px;
      line-height: 1.45;
      font-size: 12px;
    }}
    .field .label {{
      width: 92px;
      flex: 0 0 92px;
      color: var(--muted2);
    }}
    .field .value {{
      flex: 1;
      color: var(--text);
      word-break: break-word;
    }}
    .mono {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace;
      font-size: 11px;
      color: rgba(255,255,255,0.80);
      white-space: pre-wrap;
      word-break: break-word;
      background: rgba(0,0,0,0.22);
      border: 1px solid rgba(255,255,255,0.10);
      border-radius: 12px;
      padding: 10px;
    }}

    .section {{
      padding-top: 10px;
      margin-top: 10px;
      border-top: 1px solid rgba(255,255,255,0.10);
    }}
    .section:first-of-type {{
      padding-top: 0;
      margin-top: 0;
      border-top: none;
    }}
    .section-title {{
      display:flex;
      align-items:center;
      justify-content: space-between;
      gap: 10px;
      font-size: 12px;
      color: rgba(255,255,255,0.78);
      margin: 0 0 8px;
      letter-spacing: .2px;
    }}

    .chips {{
      display:flex;
      flex-wrap:wrap;
      gap: 8px;
      margin: 12px 0 14px;
    }}
    .chip {{
      display:inline-flex;
      align-items:center;
      gap: 6px;
      padding: 6px 10px;
      border-radius: 999px;
      font-size: 12px;
      line-height: 1;
      border: 1px solid rgba(255,255,255,0.18);
      background: rgba(255,255,255,0.07);
      color: rgba(255,255,255,0.92);
      user-select: none;
    }}
    .chip-dot {{
      width: 8px;
      height: 8px;
      border-radius: 999px;
      background: rgba(255,255,255,0.7);
      flex: 0 0 8px;
    }}

    .big-text {{
      font-size: 13px;
      line-height: 1.55;
      color: rgba(255,255,255,0.92);
      padding: 10px 12px;
      background: rgba(255,255,255,0.06);
      border: 1px solid rgba(255,255,255,0.10);
      border-radius: 12px;
      word-break: break-word;
      white-space: pre-wrap;
    }}

    details.fold {{
      background: rgba(255,255,255,0.04);
      border: 1px solid rgba(255,255,255,0.10);
      border-radius: 12px;
      padding: 10px 12px;
      margin-top: 18px;
      font-size: 14px;
    }}
    details.fold > summary {{
      cursor: pointer;
      list-style: none;
      outline: none;
      color: rgba(255,255,255,0.86);
      font-size: 12px;
      display:flex;
      align-items:center;
      justify-content: space-between;
      gap: 10px;
    }}
    details.fold > summary::-webkit-details-marker {{ display: none; }}
    .fold-hint {{
      color: rgba(255,255,255,0.55);
      font-size: 11px;
    }}

    .kv-grid {{
      display:grid;
      grid-template-columns: 92px 1fr;
      gap: 8px 10px;
      margin-top: 10px;
      font-size: 12px;
      line-height: 1.45;
    }}
    .kv-k {{
      color: rgba(255,255,255,0.52);
    }}
    .kv-v {{
      color: rgba(255,255,255,0.92);
      word-break: break-word;
    }}

    .hero-text {{
      font-size: 26px;
      line-height: 1.7;
      font-weight: 650;
      margin-bottom: 18px;
      color: rgba(255,255,255,0.98);
      word-break: break-word;
      white-space: pre-wrap;
    }}

    .sub-text {{
      font-size: 17px;
      line-height: 1.8;
      color: rgba(255,255,255,0.90);
      margin: 14px 0 18px;
      word-break: break-word;
      white-space: pre-wrap;
    }}

    .score-bars {{
      display: grid;
      grid-template-columns: 1fr;
      gap: 10px;
      margin: 18px 0 20px;
    }}

    .score-row {{
      display: flex;
      align-items: center;
      gap: 10px;
      font-size: 14px;
      color: rgba(255,255,255,0.75);
    }}

    .score-track {{
      position: relative;
      flex: 1;
      height: 10px;
      background: rgba(255,255,255,0.12);
      border-radius: 999px;
      overflow: hidden;
    }}

    .score-fill {{
      position: absolute;
      left: 0; top: 0; bottom: 0;
      width: 0%;
      border-radius: 999px;
    }}

    .score-fill.memory {{ background: linear-gradient(90deg, #6fd6ff, #9cffd6); }}
    .score-fill.beauty {{ background: linear-gradient(90deg, #ffd36f, #ff9f6f); }}

    .score-num {{
      width: 44px;
      text-align: right;
      font-variant-numeric: tabular-nums;
      color: rgba(255,255,255,0.9);
    }}

    #fieldReason {{
      font-size: 16px;
      line-height: 1.8;
      margin-top: 6px;
    }}

    @media (max-width: 560px) {{
      .kpi {{ grid-template-columns: 1fr; }}
      .meta-box {{ min-width: 0; }}
    }}
  </style>
</head>
<body>
  <div class="container">
    <a class="back" href="/review">← 返回 Review</a>
    <h1>墨水屏渲染效果预览</h1>
    <div class="subtitle" id="simSubtitle">
      屏幕尺寸：800 x 480（7.3" E6 六色）&nbsp;&nbsp;
      <span id="simSwatches" style="display:inline-flex; gap:6px; vertical-align:middle;">
        <span style="width:10px;height:10px;box-sizing:border-box;border-radius:50%;background:#191e21;border:1px solid rgba(255,255,255,0.70);"></span>
        <span style="width:10px;height:10px;box-sizing:border-box;border-radius:50%;background:#e8e8e8;border:1px solid rgba(255,255,255,0.45);"></span>
        <span style="width:10px;height:10px;box-sizing:border-box;border-radius:50%;background:#efde44;border:1px solid rgba(255,255,255,0.18);"></span>
        <span style="width:10px;height:10px;box-sizing:border-box;border-radius:50%;background:#b21318;border:1px solid rgba(255,255,255,0.18);"></span>
        <span style="width:10px;height:10px;box-sizing:border-box;border-radius:50%;background:#2157ba;border:1px solid rgba(255,255,255,0.18);"></span>
        <span style="width:10px;height:10px;box-sizing:border-box;border-radius:50%;background:#125f20;border:1px solid rgba(255,255,255,0.18);"></span>
      </span>
    </div>

    <div class="controls">
      <button type="button" id="rerollBtn">同一天换一张</button>
      <label style="display:inline-flex; align-items:center; gap:6px; font-size:13px; color:var(--muted);">
        屏幕模式：
        <select id="simModeSelect" style="padding:7px 10px; font-size:13px; color:var(--text); background:rgba(255,255,255,0.08); border:1px solid rgba(255,255,255,0.16); border-radius:10px;">
          <option value="73e_landscape" selected>7.3" E6 六色 · 横屏 (800×480)</option>
          <option value="73e_portrait">7.3" E6 六色 · 竖屏 (480×800)</option>
          <option value="4c_portrait">原版 7.3" 四色 · 竖屏 (480×800)</option>
        </select>
      </label>
    </div>

    <div class="status" id="statusLine"></div>

    <div class="preview-wrap">
      <div class="canvas-box">
        <canvas id="previewCanvas" width="800" height="480"></canvas>
      </div>

      <div class="meta-box">
        <div class="hero-text" id="kpiSide"></div>

        <div class="chips" id="fieldType"></div>

        <div class="sub-text" id="fieldCaption"></div>

        <div class="score-bars">
          <div class="score-row">
            <div>回忆度</div>
            <div class="score-track">
              <div class="score-fill memory" id="barMemory"></div>
            </div>
            <div class="score-num" id="numMemory"></div>
          </div>
          <div class="score-row">
            <div>美观度</div>
            <div class="score-track">
              <div class="score-fill beauty" id="barBeauty"></div>
            </div>
            <div class="score-num" id="numBeauty"></div>
          </div>
        </div>

        <div class="sub-text" id="fieldReason"></div>

        <details class="fold">
          <summary>
            <span>更多信息</span>
            <span class="fold-hint">EXIF / 路径 / 调试</span>
          </summary>

          <div class="kv-grid">
            <div class="kv-k">日期</div><div class="kv-v" id="kpiDate"></div>
            <div class="kv-k">地点</div><div class="kv-v" id="kpiLocation"></div>
            <div class="kv-k">图片URL</div><div class="kv-v" id="fieldPath"></div>
            <div class="kv-k">原始路径</div><div class="kv-v" id="fieldOrigPath"></div>
            <div class="kv-k">分辨率</div><div class="kv-v" id="fieldRes"></div>
            <div class="kv-k">方向</div><div class="kv-v" id="fieldOrientation"></div>
            <div class="kv-k">已上屏</div><div class="kv-v" id="fieldUsedAt"></div>
            <div class="kv-k">EXIF摘要</div><div class="kv-v" id="fieldExifSummary"></div>
          </div>

          <details class="fold" style="margin-top:10px;">
            <summary>
              <span>EXIF JSON</span>
              <span class="fold-hint">调试</span>
            </summary>
            <div class="mono" id="fieldExifJson"></div>
          </details>
        </details>
      </div>
    </div>
  </div>

  <script>
    const PHOTOS = {data_json};
    const SELECTED_IMG = {selected_json};

    const byDate = new Map();
    for (const p of PHOTOS) {{
      if (!p.date) continue;
      if (!byDate.has(p.date)) byDate.set(p.date, []);
      byDate.get(p.date).push(p);
    }}
    for (const [d, arr] of byDate.entries()) {{
      arr.sort((a, b) => ((b.memory ?? -1) - (a.memory ?? -1)));
    }}

    const canvas = document.getElementById('previewCanvas');
    const ctx = canvas.getContext('2d');
    const statusLine = document.getElementById('statusLine');

    const kpiDate = document.getElementById('kpiDate');
    const kpiLocation = document.getElementById('kpiLocation');
    const kpiSide = document.getElementById('kpiSide');

    const fieldPath = document.getElementById('fieldPath');
    const fieldOrigPath = document.getElementById('fieldOrigPath');
    const fieldType = document.getElementById('fieldType');
    const fieldCaption = document.getElementById('fieldCaption');
    const fieldReason = document.getElementById('fieldReason');
    const fieldRes = document.getElementById('fieldRes');
    const fieldOrientation = document.getElementById('fieldOrientation');
    const fieldUsedAt = document.getElementById('fieldUsedAt');
    const fieldExifSummary = document.getElementById('fieldExifSummary');
    const fieldExifJson = document.getElementById('fieldExifJson');

    // 评分条
    const barMemory = document.getElementById('barMemory');
    const barBeauty = document.getElementById('barBeauty');
    const numMemory = document.getElementById('numMemory');
    const numBeauty = document.getElementById('numBeauty');

    let currentDate = null;
    let currentPhoto = null;

    function formatLocation(lat, lon, city) {{
      const c = (city || '').trim();
      if (c.length > 0) return c;
      if (lat == null || lon == null) return '';
      try {{
        return Number(lat).toFixed(5) + ', ' + Number(lon).toFixed(5);
      }} catch (e) {{
        return String(lat) + ', ' + String(lon);
      }}
    }}

    function formatDateDisplay(dateStr) {{
      if (!dateStr) return '';
      const parts = dateStr.split('-');
      if (parts.length < 3) return dateStr;
      const y = parts[0];
      const m = String(parseInt(parts[1], 10));
      const d = String(parseInt(parts[2], 10));
      return y + '.' + m + '.' + d;
    }}

    function escapeHtml(s) {{
      return String(s)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
    }}

    function hashToHue(str) {{
      // 简单稳定 hash -> 0..359
      let h = 0;
      const s = String(str || '');
      for (let i = 0; i < s.length; i++) {{
        h = (h * 31 + s.charCodeAt(i)) >>> 0;
      }}
      return h % 360;
    }}

    function renderTags(tags) {{
      if (!Array.isArray(tags) || tags.length === 0) return '';
      let htmlOut = '';
      for (const t of tags) {{
        if (!t) continue;
        const hue = hashToHue(t);
        const bg = 'hsla(' + hue + ', 90%, 55%, 0.14)';
        const bd = 'hsla(' + hue + ', 90%, 55%, 0.30)';
        const dot = 'hsl(' + hue + ', 90%, 62%)';
        htmlOut += '<span class="chip" style="background:' + bg + '; border-color:' + bd + ';">'
          + '<span class="chip-dot" style="background:' + dot + ';"></span>'
          + escapeHtml(t)
          + '</span>';
      }}
      return htmlOut;
    }}

    function safeText(v) {{
      if (v === null || v === undefined) return '';
      return String(v);
    }}

    function wrapText(ctx, text, x, y, maxWidth, lineHeight, maxLines) {{
      if (!text) return;
      const words = text.split(/\\s+/);
      let line = '';
      let lineCount = 0;
      for (let n = 0; n < words.length; n++) {{
        const testLine = line ? (line + ' ' + words[n]) : words[n];
        const metrics = ctx.measureText(testLine);
        if (metrics.width > maxWidth && n > 0) {{
          ctx.fillText(line, x, y);
          line = words[n];
          y += lineHeight;
          lineCount++;
          if (lineCount >= maxLines) break;
        }} else {{
          line = testLine;
        }}
      }}
      if (line && lineCount < maxLines) ctx.fillText(line, x, y);
    }}

    function applyFourColorDither() {{
      const w = canvas.width, h = canvas.height;
      let imgData;
      try {{
        imgData = ctx.getImageData(0, 0, w, h);
      }} catch (e) {{
        statusLine.textContent = '无法从画布读取像素（跨域或图片未走 /images）：' + e;
        return;
      }}
      const data = imgData.data;

      const palette = [
        {{ r: 0, g: 0, b: 0 }},
        {{ r: 255, g: 255, b: 255 }},
        {{ r: 200, g: 0, b: 0 }},
        {{ r: 220, g: 180, b: 0 }}
      ];

      const errR = new Float32Array(w);
      const errG = new Float32Array(w);
      const errB = new Float32Array(w);
      const nextErrR = new Float32Array(w);
      const nextErrG = new Float32Array(w);
      const nextErrB = new Float32Array(w);

      function nearestColor(r, g, b) {{
        let bestIndex = 0;
        let bestDist = Infinity;
        for (let i = 0; i < palette.length; i++) {{
          const pr = palette[i].r, pg = palette[i].g, pb = palette[i].b;
          const dr = r - pr, dg = g - pg, db = b - pb;
          const dist = dr*dr + dg*dg + db*db;
          if (dist < bestDist) {{ bestDist = dist; bestIndex = i; }}
        }}
        return palette[bestIndex];
      }}

      for (let y = 0; y < h; y++) {{
        for (let x = 0; x < w; x++) {{
          const idx = (y * w + x) * 4;

          let r = data[idx] + errR[x];
          let g = data[idx + 1] + errG[x];
          let b = data[idx + 2] + errB[x];

          r = r < 0 ? 0 : (r > 255 ? 255 : r);
          g = g < 0 ? 0 : (g > 255 ? 255 : g);
          b = b < 0 ? 0 : (b > 255 ? 255 : b);

          const nc = nearestColor(r, g, b);

          data[idx] = nc.r;
          data[idx + 1] = nc.g;
          data[idx + 2] = nc.b;

          const er = r - nc.r, eg = g - nc.g, eb = b - nc.b;

          if (x + 1 < w) {{
            errR[x + 1] += er * (7 / 16);
            errG[x + 1] += eg * (7 / 16);
            errB[x + 1] += eb * (7 / 16);
          }}
          if (y + 1 < h) {{
            if (x > 0) {{
              nextErrR[x - 1] += er * (3 / 16);
              nextErrG[x - 1] += eg * (3 / 16);
              nextErrB[x - 1] += eb * (3 / 16);
            }}
            nextErrR[x] += er * (5 / 16);
            nextErrG[x] += eg * (5 / 16);
            nextErrB[x] += eb * (5 / 16);
            if (x + 1 < w) {{
              nextErrR[x + 1] += er * (1 / 16);
              nextErrG[x + 1] += eg * (1 / 16);
              nextErrB[x + 1] += eb * (1 / 16);
            }}
          }}
        }}

        if (y + 1 < h) {{
          for (let i = 0; i < w; i++) {{
            errR[i] = nextErrR[i]; errG[i] = nextErrG[i]; errB[i] = nextErrB[i];
            nextErrR[i] = 0; nextErrG[i] = 0; nextErrB[i] = 0;
          }}
        }}
      }}

      ctx.putImageData(imgData, 0, 0);
    }}

    function updateMeta(photo) {{
      if (!photo) {{
        kpiDate.textContent = '';
        kpiLocation.textContent = '';
        kpiSide.textContent = '';

        fieldPath.textContent = '';
        fieldOrigPath.textContent = '';
        fieldType.innerHTML = '';
        fieldCaption.textContent = '';
        fieldReason.textContent = '';
        fieldRes.textContent = '';
        fieldOrientation.textContent = '';
        fieldUsedAt.textContent = '';
        fieldExifSummary.textContent = '';
        fieldExifJson.textContent = '';
        // 清空评分条
        barMemory.style.width = '0%';
        barBeauty.style.width = '0%';
        numMemory.textContent = '';
        numBeauty.textContent = '';
        return;
      }}

      // 填充 meta-box 新结构
      kpiSide.textContent = photo.side ? '「' + safeText(photo.side) + '」' : '';
      fieldType.innerHTML = renderTags(photo.type);
      fieldCaption.textContent = safeText(photo.caption);

      // 评分条
      const m = photo.memory != null ? Math.max(0, Math.min(100, photo.memory)) : 0;
      const b = photo.beauty != null ? Math.max(0, Math.min(100, photo.beauty)) : 0;
      barMemory.style.width = m + '%';
      barBeauty.style.width = b + '%';
      numMemory.textContent = m ? m.toFixed(1) : '';
      numBeauty.textContent = b ? b.toFixed(1) : '';

      fieldReason.textContent = photo.reason ? '评分理由：' + safeText(photo.reason) : '';

      // 更多信息区
      const loc = formatLocation(photo.lat, photo.lon, photo.city);
      kpiDate.textContent = safeText(photo.date);
      kpiLocation.textContent = safeText(loc);
      fieldPath.textContent = safeText(photo.path);
      fieldOrigPath.textContent = safeText(photo.orig_path || '');
      const res = (safeText(photo.width) || safeText(photo.height)) ? (safeText(photo.width) + ' x ' + safeText(photo.height)) : '';
      fieldRes.textContent = res;
      fieldOrientation.textContent = safeText(photo.orientation);
      fieldUsedAt.textContent = safeText(photo.used_at);
      fieldExifSummary.textContent = safeText(photo.exif_summary);
      fieldExifJson.textContent = safeText(photo.exif_json);
    }}

    const simModeSelect = document.getElementById('simModeSelect');
    const simSubtitle = document.getElementById('simSubtitle');

    function updateSimModeHeader(mode) {{
      if (!simSubtitle) return;
      if (mode === '4c_portrait') {{
        simSubtitle.innerHTML = '屏幕尺寸：480 x 800（原版 7.3" 四色）&nbsp;&nbsp;'
          + '<span style="display:inline-flex; gap:6px; vertical-align:middle;">'
          + '<span style="width:10px;height:10px;box-sizing:border-box;border-radius:50%;background:#000;border:1px solid rgba(255,255,255,0.70);"></span>'
          + '<span style="width:10px;height:10px;box-sizing:border-box;border-radius:50%;background:#fff;border:1px solid rgba(255,255,255,0.45);"></span>'
          + '<span style="width:10px;height:10px;box-sizing:border-box;border-radius:50%;background:#c80000;border:1px solid rgba(255,255,255,0.18);"></span>'
          + '<span style="width:10px;height:10px;box-sizing:border-box;border-radius:50%;background:#e0b400;border:1px solid rgba(255,255,255,0.18);"></span>'
          + '</span>';
      }} else {{
        const sizeTxt = (mode === '73e_portrait') ? '480 x 800（7.3" E6 六色竖屏）' : '800 x 480（7.3" E6 六色横屏）';
        simSubtitle.innerHTML = '屏幕尺寸：' + sizeTxt + '&nbsp;&nbsp;'
          + '<span style="display:inline-flex; gap:6px; vertical-align:middle;">'
          + '<span style="width:10px;height:10px;box-sizing:border-box;border-radius:50%;background:#191e21;border:1px solid rgba(255,255,255,0.70);"></span>'
          + '<span style="width:10px;height:10px;box-sizing:border-box;border-radius:50%;background:#e8e8e8;border:1px solid rgba(255,255,255,0.45);"></span>'
          + '<span style="width:10px;height:10px;box-sizing:border-box;border-radius:50%;background:#efde44;border:1px solid rgba(255,255,255,0.18);"></span>'
          + '<span style="width:10px;height:10px;box-sizing:border-box;border-radius:50%;background:#b21318;border:1px solid rgba(255,255,255,0.18);"></span>'
          + '<span style="width:10px;height:10px;box-sizing:border-box;border-radius:50%;background:#2157ba;border:1px solid rgba(255,255,255,0.18);"></span>'
          + '<span style="width:10px;height:10px;box-sizing:border-box;border-radius:50%;background:#125f20;border:1px solid rgba(255,255,255,0.18);"></span>'
          + '</span>';
      }}
    }}

    function drawPreview(photo) {{
      if (!photo) {{
        statusLine.textContent = '未指定照片。请从 /review 点击某张照片进入模拟器。';
        return;
      }}

      statusLine.textContent = ''; // 正常情况不显示废话
      const mode = simModeSelect ? simModeSelect.value : '73e_landscape';
      updateSimModeHeader(mode);

      const targetW = (mode === '73e_landscape') ? 800 : 480;
      const targetH = (mode === '73e_landscape') ? 480 : 800;
      canvas.width = targetW;
      canvas.height = targetH;

      ctx.fillStyle = '#FFFFFF';
      ctx.fillRect(0, 0, canvas.width, canvas.height);

      const img = new Image();
      img.onload = function() {{
          const w = img.naturalWidth || targetW;
          const h = img.naturalHeight || targetH;
          canvas.width = w;
          canvas.height = h;
          ctx.clearRect(0, 0, w, h);
          ctx.drawImage(img, 0, 0, w, h);
        }};
      img.onerror = function() {{
        statusLine.textContent = '图片加载失败：' + photo.path;
      }};
      img.src = '/sim_render?img=' + encodeURIComponent(photo.path) + '&mode=' + encodeURIComponent(mode);
    }}

    function pickPhotoFromDate(date) {{
      const arr = byDate.get(date) || [];
      if (!arr.length) return null;

      const THRESHOLD = {float(getattr(cfg, "MEMORY_THRESHOLD", 70.0) or 70.0)};
      const candidates = arr.filter(p => p.memory != null && p.memory > THRESHOLD);
      if (candidates.length > 0) {{
        const idx = Math.floor(Math.random() * candidates.length);
        return {{ photo: candidates[idx], dateUsed: date }};
      }}

      // 兜底：当天随便挑
      const idx = Math.floor(Math.random() * arr.length);
      return {{ photo: arr[idx], dateUsed: date, fallbackNoThreshold: true }};
    }}

    function getPreviousDateStr(dateStr) {{
      if (!dateStr) return null;
      const parts = dateStr.split('-');
      if (parts.length < 3) return null;
      const y = parseInt(parts[0], 10);
      const m = parseInt(parts[1], 10);
      const d = parseInt(parts[2], 10);
      if (!y || !m || !d) return null;
      const dt = new Date(y, m - 1, d);
      dt.setDate(dt.getDate() - 1);
      const yy = dt.getFullYear();
      const mm = String(dt.getMonth() + 1).padStart(2, '0');
      const dd = String(dt.getDate()).padStart(2, '0');
      return yy + '-' + mm + '-' + dd;
    }}

    function pickPhotoWithLookback(baseDate) {{
      if (!baseDate) return null;
      let date = baseDate;
      const MAX_LOOKBACK = 30;

      for (let i = 0; i < MAX_LOOKBACK; i++) {{
        const picked = pickPhotoFromDate(date);
        if (picked && picked.photo) return picked;
        const prev = getPreviousDateStr(date);
        if (!prev) break;
        date = prev;
      }}

      // 最终兜底：目标日期没找到 map，啥也不干
      return null;
    }}

    function findSelectedPhoto() {{
      if (!SELECTED_IMG) return null;
      for (const p of PHOTOS) {{
        if (p.path === SELECTED_IMG) return p;
      }}
      return null;
    }}

    function onRerollSameDay() {{
      if (!currentDate) {{
        statusLine.textContent = '请从 /review 点击某张照片进入模拟器。';
        return;
      }}

      const pick = pickPhotoWithLookback(currentDate);
      if (!pick || !pick.photo) {{
        statusLine.textContent = '该日期及向前 30 天内没有可用照片。';
        return;
      }}

      // 如果刚好又抽到自己，尝试再抽几次
      let tries = 0;
      let chosen = pick;
      while (tries < 6 && chosen && chosen.photo && currentPhoto && chosen.photo.path === currentPhoto.path) {{
        const again = pickPhotoWithLookback(currentDate);
        if (!again || !again.photo) break;
        chosen = again;
        tries++;
      }}

      currentPhoto = chosen.photo;
      updateMeta(currentPhoto);
      drawPreview(currentPhoto);
    }}

    document.getElementById('rerollBtn').addEventListener('click', onRerollSameDay);
    if (simModeSelect) {{
      simModeSelect.addEventListener('change', function () {{
        if (currentPhoto) drawPreview(currentPhoto);
      }});
    }}

    // 默认进入：如果从 review 点进来，则显示该照片；否则提示用户从 review 进入
    const initPhoto = findSelectedPhoto();
    if (!initPhoto) {{
      updateMeta(null);
      drawPreview(null);
    }} else {{
      currentDate = initPhoto.date;
      currentPhoto = initPhoto;
      updateMeta(currentPhoto);
      drawPreview(currentPhoto);
    }}
  </script>
</body>
</html>
"""
    return html_str


# --------------------------
# Routes
# --------------------------

@app.get("/")
def index():
    if ENABLE_REVIEW_WEBUI:
        return redirect("/review")
    return Response("InkTime server running. WebUI disabled.", mimetype="text/plain; charset=utf-8")


@app.get("/review")
def review():
    _require_webui_enabled()
    try:
        page = int(request.args.get("page", "1"))
    except Exception:
        page = 1

    md = (request.args.get('md', '') or '').strip()
    sort = (request.args.get('sort', '') or 'memory').strip() or 'memory'

    rows, total_count = load_rows(page=page, page_size=REVIEW_PAGE_SIZE, md=md, sort=sort)
    if not rows:
        return Response(
            "数据库里没有可展示的数据。请先运行你的分析脚本生成评分与文案。",
            status=404,
            mimetype="text/plain; charset=utf-8",
        )

    html_str = build_html(rows, page=page, page_size=REVIEW_PAGE_SIZE, total_count=total_count)
    return Response(html_str, mimetype="text/html; charset=utf-8")


# API endpoint for md list
@app.get('/api/md_list')
def api_md_list():
    _require_webui_enabled()
    md_list = _load_all_md_list()
    return Response(json.dumps(md_list, ensure_ascii=False), mimetype='application/json; charset=utf-8')


@app.get("/sim")
def sim():
    _require_webui_enabled()
    selected_img = request.args.get("img", "")

    # 默认不再全库加载，避免 /sim 页面巨大 JSON 导致浏览器转圈
    sim_rows = []

    # 仅当从 /review 点进来且参数合法时，按“该日期 + 向前 30 天”加载
    if selected_img and isinstance(selected_img, str) and selected_img.startswith("/images/"):
        subpath = selected_img[len("/images/"):]
        try:
            p = _safe_join(IMAGE_DIR, subpath)
        except Exception:
            p = None

        if p is not None and p.exists() and p.is_file():
            meta = get_photo_meta_by_path(str(p))
            base_date = meta.get("date") if meta else ""

            if base_date:
                try:
                    from datetime import datetime, timedelta
                    dt0 = datetime.strptime(base_date, "%Y-%m-%d")
                    dates = [(dt0 - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(0, 31)]
                except Exception:
                    dates = [base_date]

                sim_rows = load_sim_rows_for_dates(dates)

    html_str = build_simulator_html(sim_rows, selected_img=selected_img)
    return Response(html_str, mimetype="text/html; charset=utf-8")


@app.get("/images/<path:subpath>")
def images(subpath: str):
    _require_webui_enabled()
    try:
        p = _safe_join(IMAGE_DIR, subpath)
    except Exception:
        abort(400)
    return _send_static_file(p)

@app.get("/sim_render")
def sim_render():
    _require_webui_enabled()

    img_uri = request.args.get("img", "")
    if not img_uri or not img_uri.startswith("/images/"):
        abort(400)

    subpath = img_uri[len("/images/"):]
    try:
        p = _safe_join(IMAGE_DIR, subpath)
    except Exception:
        abort(400)

    if not p.exists() or not p.is_file():
        abort(404)

    meta = get_photo_meta_by_path(str(p))
    if meta is None:
        # 兜底：DB 没命中就渲染纯图（不建议长期这样）
        meta = {
            "path": str(p),
            "date": "",
            "side": "",
            "memory": None,
            "lat": None,
            "lon": None,
            "city": "",
        }

    mode = (request.args.get("mode", "") or "73e_landscape").strip().lower()
    palette_mode = (request.args.get("palette", "") or str(getattr(cfg, "E6_PALETTE_MODE", "calibrated") or "calibrated")).strip().lower()
    if palette_mode not in ("calibrated", "standard"):
        palette_mode = "calibrated"

    try:
        if mode in ("73e_landscape", "73e_portrait"):
            orient = "landscape" if mode == "73e_landscape" else "portrait"
            rc = rdp73e.get_runtime_config()
            req_text_mode = (request.args.get("text_mode", "") or "").strip().lower() or None
            idx_img = rdp73e.render_e6_indexed(
                meta,
                orientation=orient,
                palette_mode=palette_mode,
                font_path=rc["font_path"],
                saturation=rc["saturation"],
                contrast=rc["contrast"],
                sharpness=rc["sharpness"],
                crop_mode=rc["crop_mode"],
                text_threshold=rc["text_threshold"],
                text_mode=req_text_mode or rc["text_render_mode"],
                supersample_scale=rc["text_supersample_scale"],
                typography=rc["typography"],
            )
            img_dithered = rdp73e.indexed_to_preview_rgb(idx_img, palette_mode=palette_mode)
        else:
            img = rdp.render_image(meta)
            img_dithered = rdp.apply_four_color_dither(img)

        bio = BytesIO()
        img_dithered.save(bio, format="PNG")
        bio.seek(0)
        return send_file(bio, mimetype="image/png", as_attachment=False)
    except Exception:
        abort(500)

@app.get("/static/inktime/<key>/photo_<int:idx>.bin")
def esp_photo(key: str, idx: int):
    if key != DOWNLOAD_KEY:
        abort(404)
    if idx < 0 or idx >= DAILY_PHOTO_QUANTITY:
        abort(404)
    p = BIN_OUTPUT_DIR / f"photo_{idx}.bin"
    return _send_static_file(p)


@app.get("/static/inktime/<key>/latest.bin")
def esp_latest(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    p = BIN_OUTPUT_DIR / "latest.bin"
    return _send_static_file(p)


@app.get("/static/inktime/<key>/preview.png")
def esp_preview(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    p = BIN_OUTPUT_DIR / "preview.png"
    return _send_static_file(p)


# --------------------------
# Waveshare RPi Zero PhotoPainter (7.3" E6) 下载接口
# --------------------------

@app.get("/static/inktime/<key>/73e/meta.json")
def rpi_73e_meta(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    p = BIN_OUTPUT_DIR / "73e" / "meta.json"
    return _send_static_file(p)


@app.get("/static/inktime/<key>/73e/<orientation>/photo_<int:idx>.bin")
def rpi_73e_photo_bin(key: str, orientation: str, idx: int):
    if key != DOWNLOAD_KEY:
        abort(404)
    if orientation not in rdp73e.VALID_ORIENTATIONS:
        abort(404)
    if idx < 0 or idx >= 1000:
        abort(404)
    p = BIN_OUTPUT_DIR / "73e" / orientation / f"photo_{idx}.bin"
    return _send_static_file(p)


@app.get("/static/inktime/<key>/73e/<orientation>/photo_<int:idx>.png")
def rpi_73e_photo_png(key: str, orientation: str, idx: int):
    if key != DOWNLOAD_KEY:
        abort(404)
    if orientation not in rdp73e.VALID_ORIENTATIONS:
        abort(404)
    if idx < 0 or idx >= 1000:
        abort(404)
    p = BIN_OUTPUT_DIR / "73e" / orientation / f"photo_{idx}.png"
    return _send_static_file(p)


@app.get("/static/inktime/<key>/73e/<orientation>/latest.bin")
def rpi_73e_latest_bin(key: str, orientation: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    if orientation not in rdp73e.VALID_ORIENTATIONS:
        abort(404)
    p = BIN_OUTPUT_DIR / "73e" / orientation / "latest.bin"
    return _send_static_file(p)


@app.get("/static/inktime/<key>/73e/<orientation>/preview.png")
def rpi_73e_preview_png(key: str, orientation: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    if orientation not in rdp73e.VALID_ORIENTATIONS:
        abort(404)
    p = BIN_OUTPUT_DIR / "73e" / orientation / "preview.png"
    return _send_static_file(p)


_RPI_73E_RANDOM_LOCK = threading.Lock()


@app.route("/static/inktime/<key>/73e/random", methods=["POST", "GET"])
def rpi_73e_random_render(key: str):
    """从全库随机抽一张照片并实时渲染横/竖双方向 7.3" E6 显存与预览图。"""
    if key != DOWNLOAD_KEY:
        abort(404)

    exclude_ids: list[str] = []
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        raw_ex = body.get("exclude") or []
        if isinstance(raw_ex, list):
            exclude_ids = [str(x).strip() for x in raw_ex if str(x).strip()]
    else:
        raw_q = (request.args.get("exclude") or "").strip()
        if raw_q:
            exclude_ids = [x.strip() for x in raw_q.split(",") if x.strip()]

    try:
        with _RPI_73E_RANDOM_LOCK:
            meta = rdp73e.render_random_photo_on_demand(
                exclude_ids=exclude_ids,
                db_path=DB_PATH,
                output_root=BIN_OUTPUT_DIR,
            )
        return jsonify(meta)
    except (FileNotFoundError, RuntimeError) as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.get("/static/inktime/<key>/73e/random_meta.json")
def rpi_73e_random_meta(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    p = BIN_OUTPUT_DIR / "73e" / "random_meta.json"
    return _send_static_file(p)


@app.get("/static/inktime/<key>/73e/<orientation>/random.bin")
def rpi_73e_random_bin(key: str, orientation: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    if orientation not in rdp73e.VALID_ORIENTATIONS:
        abort(404)
    p = BIN_OUTPUT_DIR / "73e" / orientation / "random.bin"
    return _send_static_file(p)


@app.get("/static/inktime/<key>/73e/<orientation>/random.png")
def rpi_73e_random_png(key: str, orientation: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    if orientation not in rdp73e.VALID_ORIENTATIONS:
        abort(404)
    p = BIN_OUTPUT_DIR / "73e" / orientation / "random.png"
    return _send_static_file(p)


ANALYZE_MANAGER = AnalyzeTaskManager(root_dir=ROOT_DIR, db_path=DB_PATH)


def _handle_analyze_start():
    body = request.get_json(silent=True) or {}
    try:
        concurrency = int(body.get("concurrency", 2))
    except Exception:
        concurrency = 2
    auto_render = bool(body.get("auto_render", True))
    started, status = ANALYZE_MANAGER.start(concurrency=concurrency, auto_render=auto_render)
    return jsonify({"started": started, **status}), (200 if started else 409)


@app.post("/static/inktime/<key>/73e/analyze/start")
def rpi_73e_analyze_start(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    return _handle_analyze_start()


@app.get("/static/inktime/<key>/73e/analyze/status")
def rpi_73e_analyze_status(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    return jsonify(ANALYZE_MANAGER.get_status())


@app.post("/static/inktime/<key>/73e/analyze/cancel")
def rpi_73e_analyze_cancel(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    return jsonify(ANALYZE_MANAGER.cancel())


@app.post("/api/analyze/start")
def webui_analyze_start():
    _require_webui_enabled()
    return _handle_analyze_start()


@app.get("/api/analyze/status")
def webui_analyze_status():
    _require_webui_enabled()
    return jsonify(ANALYZE_MANAGER.get_status())


@app.post("/api/analyze/cancel")
def webui_analyze_cancel():
    _require_webui_enabled()
    return jsonify(ANALYZE_MANAGER.cancel())


def _build_server_stats() -> dict:
    import datetime as _dt
    import os as _os

    analyze_snap = ANALYZE_MANAGER.get_status()
    meta_path = BIN_OUTPUT_DIR / "73e" / "meta.json"
    daily_meta: dict = {}
    if meta_path.exists():
        try:
            daily_meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            daily_meta = {}
    sel_info = daily_meta.get("selection_info") or {}
    return {
        "ok": True,
        "server_time": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "db_exists": DB_PATH.exists(),
        "db_analyzed_count": int(analyze_snap.get("db_analyzed_count", 0)),
        "daily_target_date": daily_meta.get("target_date", ""),
        "daily_generated_at": daily_meta.get("generated_at", ""),
        "daily_count": int(daily_meta.get("count", 0) or 0),
        "daily_used_md": sel_info.get("used_md", ""),
        "daily_fallback_diverse": bool(sel_info.get("fallback_diverse", False)),
        "analyze_status": analyze_snap.get("status", "idle"),
        "proxy_configured": bool(_os.environ.get("HTTPS_PROXY") or _os.environ.get("HTTP_PROXY")),
    }


@app.get("/healthz")
def healthz():
    return jsonify({"ok": True, "db_exists": DB_PATH.exists()})


@app.get("/static/inktime/<key>/73e/stats")
def rpi_73e_stats(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    return jsonify(_build_server_stats())


@app.get("/api/stats")
def webui_stats():
    _require_webui_enabled()
    return jsonify(_build_server_stats())


DEVICE_TELEMETRY_STORE = DeviceTelemetryStore(logs_dir=BIN_OUTPUT_DIR.parent / "logs")


@app.post("/static/inktime/<key>/73e/device/report")
def rpi_73e_device_report(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    if request.content_length and request.content_length > MAX_REPORT_BYTES:
        return jsonify({"error": f"上报体超过大小限制 ({MAX_REPORT_BYTES} bytes)"}), 413
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "请求体必须为 JSON 对象"}), 400
    res = DEVICE_TELEMETRY_STORE.save_report(payload, remote_ip=request.remote_addr or "")
    return jsonify(res)


@app.get("/static/inktime/<key>/73e/device/latest")
def rpi_73e_device_latest(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    try:
        limit = max(1, min(200, int(request.args.get("limit", "50"))))
    except Exception:
        limit = 50
    return jsonify(DEVICE_TELEMETRY_STORE.get_latest_and_history(limit=limit))


@app.get("/api/device/latest")
def webui_device_latest():
    _require_webui_enabled()
    try:
        limit = max(1, min(200, int(request.args.get("limit", "50"))))
    except Exception:
        limit = 50
    return jsonify(DEVICE_TELEMETRY_STORE.get_latest_and_history(limit=limit))


@app.get("/device")
def webui_device_page():
    _require_webui_enabled()
    return Response(DEVICE_DASHBOARD_HTML, mimetype="text/html; charset=utf-8")


# ========== 产品化字体与文字风格配置 API（供树莓派 Web 控制台免改代码实时调节） ==========

def _get_typography_settings_file() -> Path:
    return BIN_OUTPUT_DIR.parent / "typography_settings.json"


def _handle_typography_get():
    from text_renderer import (
        DEFAULT_UI_TYPOGRAPHY_SETTINGS,
        FontRegistry,
        UI_DATE_COLORS,
        UI_SIZE_PRESETS,
        UI_STYLE_PRESETS,
        UI_WEIGHT_LEVELS,
        friendly_font_label,
        inspect_font_file,
        list_friendly_fonts,
        load_ui_typography_settings,
    )

    rc = rdp73e.get_runtime_config()
    settings_file = _get_typography_settings_file()
    saved = load_ui_typography_settings(settings_file)
    current = saved if saved is not None else dict(DEFAULT_UI_TYPOGRAPHY_SETTINGS)

    reg = FontRegistry(rc.get("font_dirs") or None)
    default_font_path = rdp73e.resolve_font_path(rc.get("font_path"))
    default_font_label = "系统自动选择"
    if default_font_path and default_font_path.is_file():
        reg.register_file(default_font_path)
        specs = inspect_font_file(default_font_path)
        default_font_label = friendly_font_label(specs[0]) if specs else default_font_path.stem

    return jsonify(
        {
            "ok": True,
            "customized": saved is not None,
            "settings": current,
            "default_font_label": default_font_label,
            "style_presets": list(UI_STYLE_PRESETS),
            "weight_levels": list(UI_WEIGHT_LEVELS),
            "size_presets": list(UI_SIZE_PRESETS),
            "date_colors": list(UI_DATE_COLORS),
            "fonts": list_friendly_fonts(reg),
        }
    )


def _handle_typography_save():
    from text_renderer import (
        DEFAULT_UI_TYPOGRAPHY_SETTINGS,
        FontRegistry,
        build_typography_from_ui_settings,
        save_ui_typography_settings,
    )

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        body = {}

    settings_file = _get_typography_settings_file()
    reset = bool(body.get("reset", False))
    rerender = bool(body.get("rerender", True))

    rc = rdp73e.get_runtime_config()
    reg = FontRegistry(rc.get("font_dirs") or None)
    default_font_path = rdp73e.resolve_font_path(rc.get("font_path"))

    if reset:
        try:
            settings_file.unlink(missing_ok=True)
        except Exception:
            pass
        saved = dict(DEFAULT_UI_TYPOGRAPHY_SETTINGS)
        built_typo = None
    else:
        saved = save_ui_typography_settings(settings_file, body)
        built_typo = build_typography_from_ui_settings(saved, default_font=default_font_path, registry=reg)

    rerendered = False
    rerender_error = ""
    if rerender and DB_PATH.exists():
        try:
            rdp73e.render_daily_batch(
                db_path=DB_PATH,
                output_root=BIN_OUTPUT_DIR,
                typography=built_typo,
                text_mode="legacy" if reset else (built_typo.default_mode if built_typo else None),
                text_threshold=165 if reset else (built_typo.default_threshold if built_typo else None),
            )
            rerendered = True
        except Exception as exc:
            rerender_error = str(exc)

    return jsonify(
        {
            "ok": True,
            "reset": reset,
            "settings": saved,
            "rerendered": rerendered,
            "rerender_error": rerender_error,
        }
    )


def _handle_typography_preview():
    from PIL import Image
    from text_renderer import (
        FontRegistry,
        TextRenderer,
        build_typography_from_ui_settings,
        composite_text_mask,
        load_ui_typography_settings,
        normalize_ui_typography_settings,
        render_text_bar_layers,
    )

    rc = rdp73e.get_runtime_config()
    base_settings = load_ui_typography_settings(_get_typography_settings_file()) or {}
    merged = dict(base_settings)
    for k in ("style_preset", "weight_level", "size_preset", "caption_font", "meta_font", "date_color"):
        if k in request.args and str(request.args.get(k, "")).strip() != "":
            merged[k] = str(request.args.get(k, "")).strip()

    clean = normalize_ui_typography_settings(merged)
    reg = FontRegistry(rc.get("font_dirs") or None)
    default_font_path = rdp73e.resolve_font_path(rc.get("font_path"))
    if default_font_path and default_font_path.is_file():
        reg.register_file(default_font_path)

    typo = build_typography_from_ui_settings(clean, default_font=default_font_path, registry=reg)
    tr = TextRenderer(registry=reg)

    sample_text = (request.args.get("text") or "它们在枝头聚众闹事，落单的却是一场无声雪。").strip()
    bar_w = rdp73e.EPD_WIDTH
    bar_h = typo.landscape_bar_height

    pal_img = rdp73e._build_palette_image(rc["palette_mode"])
    canvas_p = Image.new("P", (bar_w, bar_h), color=int(typo.bar_bg_color_index))
    canvas_p.putpalette(pal_img.getpalette())

    layers = render_text_bar_layers(
        side_text=sample_text,
        date_display="2025.3.22",
        loc_display="上海",
        width=bar_w,
        height=bar_h,
        orientation="landscape",
        typography=typo,
        renderer=tr,
    )
    for i_layer, (mask_1bit, fg_idx) in enumerate(layers):
        composite_text_mask(
            canvas_p,
            mask_1bit,
            (0, 0),
            fg_index=fg_idx,
            bg_index=int(typo.bar_bg_color_index),
            fill_bg=(i_layer == 0),
        )

    preview_rgb = rdp73e.indexed_to_preview_rgb(canvas_p, palette_mode=rc["palette_mode"])
    zoom = 2 if str(request.args.get("zoom", "1")).strip() == "2" else 1
    if zoom == 2:
        preview_rgb = preview_rgb.resize((bar_w * 2, bar_h * 2), Image.Resampling.NEAREST)

    bio = BytesIO()
    preview_rgb.save(bio, format="PNG")
    bio.seek(0)
    resp = send_file(bio, mimetype="image/png", as_attachment=False)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/static/inktime/<key>/73e/typography")
def rpi_73e_typography_get(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    return _handle_typography_get()


@app.post("/static/inktime/<key>/73e/typography")
def rpi_73e_typography_save(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    return _handle_typography_save()


@app.get("/static/inktime/<key>/73e/typography/preview.png")
def rpi_73e_typography_preview(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    return _handle_typography_preview()


@app.get("/api/typography")
def webui_typography_get():
    _require_webui_enabled()
    return _handle_typography_get()


@app.post("/api/typography")
def webui_typography_save():
    _require_webui_enabled()
    return _handle_typography_save()


@app.get("/api/typography/preview.png")
def webui_typography_preview():
    _require_webui_enabled()
    return _handle_typography_preview()


# ========== 创意玩法：艺术重绘风格 & 懂天气选片 API ==========

def _get_creative_settings_file() -> Path:
    return BIN_OUTPUT_DIR.parent / "creative_settings.json"


def _get_art_cache_dir() -> Path:
    return BIN_OUTPUT_DIR.parent / "art_cache"


def _get_weather_cache_file() -> Path:
    return BIN_OUTPUT_DIR.parent / "weather_cache.json"


def _read_latest_creative_meta() -> dict:
    meta_path = BIN_OUTPUT_DIR / "73e" / "meta.json"
    if not meta_path.is_file():
        return {}
    try:
        doc = json.loads(meta_path.read_text(encoding="utf-8"))
        if isinstance(doc, dict):
            return doc.get("creative") if isinstance(doc.get("creative"), dict) else {}
    except Exception:
        pass
    return {}


def _get_paintings_cache_dir() -> Path:
    return BIN_OUTPUT_DIR.parent / "paintings_cache"


_PAINTINGS_SYNC_LOCK = threading.Lock()


def _handle_creative_get():
    from art_stylizer import (
        DEFAULT_CREATIVE_SETTINGS,
        UI_ART_ENGINES,
        UI_ART_INTENSITIES,
        UI_ART_STYLES,
        UI_WEATHER_MODES,
        get_art_cache_stats,
        load_creative_settings,
    )
    from oil_painting_gallery import (
        UI_DISPLAY_SOURCES,
        UI_FRAMING_MODES,
        UI_PAINTING_GENRES,
        get_paintings_status,
    )
    from weather_curator import fetch_weather_snapshot

    settings_file = _get_creative_settings_file()
    saved = load_creative_settings(settings_file)
    current = saved if saved is not None else dict(DEFAULT_CREATIVE_SETTINGS)

    weather_snap = None
    if current.get("weather_enabled") or str(request.args.get("with_weather", "")).strip() == "1":
        weather_snap = fetch_weather_snapshot(
            city=str(current.get("weather_city") or "上海"),
            cache_path=_get_weather_cache_file(),
            timeout=5.0,
        )

    return jsonify(
        {
            "ok": True,
            "customized": saved is not None,
            "settings": current,
            "display_sources": list(UI_DISPLAY_SOURCES),
            "framing_modes": list(UI_FRAMING_MODES),
            "painting_genres": list(UI_PAINTING_GENRES),
            "art_styles": list(UI_ART_STYLES),
            "art_engines": list(UI_ART_ENGINES),
            "art_intensities": list(UI_ART_INTENSITIES),
            "weather_modes": list(UI_WEATHER_MODES),
            "art_cache": get_art_cache_stats(_get_art_cache_dir()),
            "paintings_status": get_paintings_status(_get_paintings_cache_dir()),
            "weather": weather_snap,
            "latest_creative": _read_latest_creative_meta(),
        }
    )


def _handle_creative_save():
    from art_stylizer import (
        DEFAULT_CREATIVE_SETTINGS,
        save_creative_settings,
    )

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        body = {}

    settings_file = _get_creative_settings_file()
    reset = bool(body.get("reset", False))
    rerender = bool(body.get("rerender", True))

    if reset:
        try:
            settings_file.unlink(missing_ok=True)
        except Exception:
            pass
        saved = dict(DEFAULT_CREATIVE_SETTINGS)
    else:
        saved = save_creative_settings(settings_file, body)

    rerendered = False
    rerender_error = ""
    creative_result: dict = {}
    if rerender and (DB_PATH.exists() or saved.get("display_source") == "paintings"):
        try:
            meta = rdp73e.render_daily_batch(
                db_path=DB_PATH,
                output_root=BIN_OUTPUT_DIR,
                paintings_cache_dir=_get_paintings_cache_dir(),
                creative_settings=saved,
            )
            rerendered = True
            creative_result = meta.get("creative") if isinstance(meta.get("creative"), dict) else {}
        except Exception as exc:
            rerender_error = str(exc)

    return jsonify(
        {
            "ok": True,
            "reset": reset,
            "settings": saved,
            "rerendered": rerendered,
            "rerender_error": rerender_error,
            "creative_result": creative_result,
        }
    )


def _handle_creative_weather():
    from art_stylizer import DEFAULT_CREATIVE_SETTINGS, load_creative_settings
    from weather_curator import fetch_weather_snapshot

    saved = load_creative_settings(_get_creative_settings_file()) or dict(DEFAULT_CREATIVE_SETTINGS)
    city = str(request.args.get("city") or saved.get("weather_city") or "上海").strip()
    force = str(request.args.get("force", "1")).strip() in ("1", "true", "yes")
    snap = fetch_weather_snapshot(
        city=city,
        cache_path=_get_weather_cache_file(),
        force_refresh=force,
        timeout=8.0,
    )
    if snap is None:
        return jsonify({"ok": False, "error": f"未能获取「{city}」天气，请检查城市名或网络连接"}), 502
    return jsonify({"ok": True, "weather": snap})


def _pick_preview_photo_item() -> dict | None:
    if not DB_PATH.exists():
        return None
    try:
        items = rdp73e.load_library_rows(DB_PATH)
    except Exception:
        return None
    if not items:
        return None

    # 优先使用当前正在展示的 photo_0
    meta_path = BIN_OUTPUT_DIR / "73e" / "meta.json"
    if meta_path.is_file():
        try:
            doc = json.loads(meta_path.read_text(encoding="utf-8"))
            photos = doc.get("photos") or []
            if photos and isinstance(photos[0], dict):
                pid = str(photos[0].get("photo_id") or "")
                if pid:
                    for it in items:
                        if it.get("photo_id") == pid:
                            return it
        except Exception:
            pass
    return items[0]


def _handle_creative_preview():
    from PIL import Image, ImageDraw
    from art_stylizer import (
        apply_local_art_style,
        load_creative_settings,
        normalize_creative_settings,
    )
    from oil_painting_gallery import fit_image_adaptive
    from weather_curator import fetch_weather_snapshot

    rc = rdp73e.get_runtime_config()
    base_settings = load_creative_settings(_get_creative_settings_file()) or {}
    merged = dict(base_settings)
    for k in (
        "display_source",
        "framing_mode",
        "painting_genre",
        "painting_enhance",
        "art_style",
        "art_engine",
        "art_intensity",
        "weather_city",
    ):
        if k in request.args and str(request.args.get(k, "")).strip() != "":
            merged[k] = str(request.args.get(k, "")).strip()
    for bk in ("art_ukiyoe_seal", "weather_enabled", "weather_show_badge"):
        if bk in request.args:
            merged[bk] = str(request.args.get(bk, "")).strip().lower() in ("1", "true", "yes", "on")

    orient = str(request.args.get("orientation") or "landscape").strip().lower()
    if orient not in rdp73e.VALID_ORIENTATIONS:
        orient = "landscape"

    clean = normalize_creative_settings(merged)
    weather_badge = ""
    if clean.get("weather_enabled") and clean.get("weather_show_badge"):
        snap = fetch_weather_snapshot(
            city=str(clean.get("weather_city") or "上海"),
            cache_path=_get_weather_cache_file(),
            timeout=3.0,
        )
        if snap:
            weather_badge = str(snap.get("badge") or "")

    item = _pick_preview_photo_item()
    if item is not None:
        indexed_img = rdp73e.render_e6_indexed(
            item,
            orientation=orient,
            palette_mode=rc["palette_mode"],
            font_path=rc["font_path"],
            saturation=rc["saturation"],
            contrast=rc["contrast"],
            sharpness=rc["sharpness"],
            crop_mode=rc["crop_mode"],
            text_threshold=rc["text_threshold"],
            text_mode=rc["text_render_mode"],
            supersample_scale=rc["text_supersample_scale"],
            typography=rc["typography"] if rc.get("ui_typography_active") else None,
            creative_settings=clean,
            art_cache_dir=_get_art_cache_dir(),
            allow_ai_call=False,
            weather_badge=weather_badge,
        )
        preview_rgb = rdp73e.indexed_to_preview_rgb(indexed_img, palette_mode=rc["palette_mode"])
    else:
        # 尚无照片入库时生成示意风景预览图，避免空白报错
        area_w, area_h = (rdp73e.EPD_WIDTH, 396) if orient == "landscape" else (rdp73e.EPD_HEIGHT, 700)
        demo = Image.new("RGB", (600, 800), (132, 184, 232))
        d = ImageDraw.Draw(demo)
        d.ellipse([400, 60, 520, 180], fill=(242, 198, 62))
        d.polygon([(0, 800), (220, 340), (480, 800)], fill=(48, 128, 76))
        d.polygon([(240, 800), (470, 390), (600, 800)], fill=(38, 86, 158))
        d.rectangle([140, 540, 290, 800], fill=(214, 58, 42))
        styled = apply_local_art_style(
            demo,
            style=clean["art_style"],
            intensity=clean["art_intensity"],
            ukiyoe_seal=bool(clean["art_ukiyoe_seal"]),
        )
        framed, _ = fit_image_adaptive(styled, area_w, area_h, framing_mode=clean["framing_mode"])
        pal_img = rdp73e._build_palette_image(rc["palette_mode"])
        idx = framed.quantize(palette=pal_img, dither=Image.Dither.FLOYDSTEINBERG)
        preview_rgb = rdp73e.indexed_to_preview_rgb(idx, palette_mode=rc["palette_mode"])

    bio = BytesIO()
    preview_rgb.save(bio, format="PNG")
    bio.seek(0)
    resp = send_file(bio, mimetype="image/png", as_attachment=False)
    resp.headers["Cache-Control"] = "no-store"
    return resp


# ========== 世界油画展 API（拉取缓存 / 换一幅油画 / 装裱实时预览） ==========

def _handle_paintings_status():
    from oil_painting_gallery import (
        UI_DISPLAY_SOURCES,
        UI_FRAMING_MODES,
        UI_PAINTING_GENRES,
        get_paintings_status,
    )

    st = get_paintings_status(_get_paintings_cache_dir())
    return jsonify(
        {
            "ok": True,
            **st,
            "display_sources": list(UI_DISPLAY_SOURCES),
            "framing_modes": list(UI_FRAMING_MODES),
            "painting_genres": list(UI_PAINTING_GENRES),
        }
    )


def _handle_paintings_sync():
    from oil_painting_gallery import sync_paintings_cache

    body = request.get_json(silent=True) or {}
    try:
        limit = max(1, min(25, int(body.get("limit", 8))))
    except Exception:
        limit = 8
    genre = str(body.get("genre") or "all").strip().lower()
    discover_new = bool(body.get("discover_new", False))
    force_discover = bool(body.get("force_discover", discover_new))
    rc = rdp73e.get_runtime_config()

    with _PAINTINGS_SYNC_LOCK:
        res = sync_paintings_cache(
            cache_dir=_get_paintings_cache_dir(),
            limit=limit,
            genre=genre,
            discover_new=discover_new,
            force_discover=force_discover,
            api_channels=rc.get("api_channels"),
        )
    return jsonify(res)


def _handle_paintings_random():
    from art_stylizer import load_creative_settings, normalize_creative_settings

    exclude_ids: list[str] = []
    pref_orient: str | None = None
    genre: str | None = None
    overrides: dict = {}

    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        raw_ex = body.get("exclude") or []
        if isinstance(raw_ex, list):
            exclude_ids = [str(x).strip() for x in raw_ex if str(x).strip()]
        if body.get("orientation") in rdp73e.VALID_ORIENTATIONS:
            pref_orient = str(body["orientation"])
        if body.get("genre"):
            genre = str(body["genre"]).strip()
        for k in ("framing_mode", "painting_enhance", "painting_genre"):
            if body.get(k):
                overrides[k] = str(body[k]).strip()
    else:
        raw_q = (request.args.get("exclude") or "").strip()
        if raw_q:
            exclude_ids = [x.strip() for x in raw_q.split(",") if x.strip()]
        if request.args.get("orientation") in rdp73e.VALID_ORIENTATIONS:
            pref_orient = str(request.args.get("orientation"))
        if request.args.get("genre"):
            genre = str(request.args.get("genre")).strip()
        for k in ("framing_mode", "painting_enhance", "painting_genre"):
            if request.args.get(k):
                overrides[k] = str(request.args.get(k)).strip()

    base_settings = load_creative_settings(_get_creative_settings_file()) or {}
    merged = {**base_settings, **overrides}
    clean_creative = normalize_creative_settings(merged)

    try:
        with _RPI_73E_RANDOM_LOCK:
            meta = rdp73e.render_random_painting_on_demand(
                exclude_ids=exclude_ids,
                preferred_orientation=pref_orient,
                genre=genre or clean_creative.get("painting_genre"),
                output_root=BIN_OUTPUT_DIR,
                paintings_cache_dir=_get_paintings_cache_dir(),
                creative_settings=clean_creative,
            )
        return jsonify(meta)
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 502
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


def _handle_paintings_preview():
    from PIL import Image, ImageDraw
    from art_stylizer import load_creative_settings, normalize_creative_settings
    from oil_painting_gallery import (
        fit_image_adaptive,
        load_painting_catalog,
        optimize_oil_painting_for_e6,
        painting_entry_to_render_item,
        pick_paintings_for_display,
    )

    rc = rdp73e.get_runtime_config()
    base_settings = load_creative_settings(_get_creative_settings_file()) or {}
    merged = dict(base_settings)
    for k in ("framing_mode", "painting_enhance", "painting_genre"):
        if request.args.get(k):
            merged[k] = str(request.args.get(k)).strip()
    clean = normalize_creative_settings(merged)

    orient = str(request.args.get("orientation") or "landscape").strip().lower()
    if orient not in rdp73e.VALID_ORIENTATIONS:
        orient = "landscape"
    painting_id = str(request.args.get("painting_id") or "").strip()
    cache_dir = _get_paintings_cache_dir()

    item: dict | None = None
    if painting_id:
        for entry in load_painting_catalog(cache_dir):
            if entry["id"] == painting_id and entry.get("is_cached"):
                item = painting_entry_to_render_item(entry, Path(entry["local_path"]))
                break

    if item is None:
        # 优先取已缓存且方向匹配的油画（秒响应）；若本地未缓存则按需拉取 1 幅
        picks = pick_paintings_for_display(
            cache_dir=cache_dir,
            count=1,
            orientation=orient,
            genre=clean["painting_genre"],
            allow_download=False,
        )
        if not picks:
            picks = pick_paintings_for_display(
                cache_dir=cache_dir,
                count=1,
                orientation=orient,
                genre=clean["painting_genre"],
                allow_download=True,
            )
        if picks:
            item = picks[0]

    if item is not None:
        indexed_img = rdp73e.render_e6_indexed(
            item,
            orientation=orient,
            palette_mode=rc["palette_mode"],
            font_path=rc["font_path"],
            saturation=rc["saturation"],
            contrast=rc["contrast"],
            sharpness=rc["sharpness"],
            crop_mode=rc["crop_mode"],
            text_threshold=rc["text_threshold"],
            text_mode=rc["text_render_mode"],
            supersample_scale=rc["text_supersample_scale"],
            typography=rc["typography"] if rc.get("ui_typography_active") else None,
            creative_settings=clean,
            allow_ai_call=False,
            weather_badge="",
        )
        preview_rgb = rdp73e.indexed_to_preview_rgb(indexed_img, palette_mode=rc["palette_mode"])
    else:
        # 离线且未缓存时生成一幅印象派风格示意油画，供用户预览装裱与底栏效果
        import tempfile

        demo = Image.new("RGB", (600, 760), (42, 68, 128))
        d = ImageDraw.Draw(demo)
        d.ellipse([360, 70, 490, 200], fill=(245, 206, 72))
        d.ellipse([70, 110, 210, 250], fill=(224, 216, 168))
        d.polygon([(0, 760), (200, 390), (430, 760)], fill=(38, 102, 68))
        d.polygon([(260, 760), (470, 430), (600, 760)], fill=(198, 72, 46))
        d.rectangle([0, 620, 600, 760], fill=(28, 52, 96))
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tf:
            demo_path = Path(tf.name)
            demo.save(demo_path, format="JPEG", quality=92)
        try:
            demo_item = {
                "photo_id": "oil_demo",
                "is_painting": True,
                "path": str(demo_path),
                "date": "《星夜示意画》 · 离线预览",
                "city": "1889 · 点击「缓存名画库」加载真迹",
                "side": "点击「缓存名画库」即可从芝加哥与大都会博物馆拉取 21 幅高清世界油画真迹。",
                "lat": None,
                "lon": None,
            }
            indexed_img = rdp73e.render_e6_indexed(
                demo_item,
                orientation=orient,
                palette_mode=rc["palette_mode"],
                font_path=rc["font_path"],
                crop_mode=rc["crop_mode"],
                text_threshold=rc["text_threshold"],
                text_mode=rc["text_render_mode"],
                supersample_scale=rc["text_supersample_scale"],
                typography=rc["typography"] if rc.get("ui_typography_active") else None,
                creative_settings=clean,
                allow_ai_call=False,
                weather_badge="",
            )
            preview_rgb = rdp73e.indexed_to_preview_rgb(indexed_img, palette_mode=rc["palette_mode"])
        finally:
            demo_path.unlink(missing_ok=True)

    bio = BytesIO()
    preview_rgb.save(bio, format="PNG")
    bio.seek(0)
    resp = send_file(bio, mimetype="image/png", as_attachment=False)
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _handle_paintings_list():
    from oil_painting_gallery import get_paintings_status, list_paintings

    filter_mode = str(request.args.get("filter") or "all").strip().lower()
    cached_only = str(request.args.get("cached_only") or "1").strip().lower() not in ("0", "false", "no")
    cache_dir = _get_paintings_cache_dir()
    items = list_paintings(cache_dir, filter_mode=filter_mode, cached_only=cached_only)
    st = get_paintings_status(cache_dir)
    return jsonify(
        {
            "ok": True,
            "filter": filter_mode,
            "items": items,
            "cached_total": st["cached_total"],
            "catalog_total": st["catalog_total"],
            "liked_total": st["liked_total"],
            "disliked_total": st["disliked_total"],
            "last_auto_sync_date": st["last_auto_sync_date"],
        }
    )


def _handle_paintings_thumb(painting_id: str):
    from oil_painting_gallery import get_or_create_painting_thumb

    p = get_or_create_painting_thumb(_get_paintings_cache_dir(), painting_id=painting_id)
    if p is None or not p.is_file():
        abort(404)
    resp = send_file(p, mimetype="image/jpeg", as_attachment=False)
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp


def _handle_paintings_like():
    from oil_painting_gallery import set_painting_like

    body = request.get_json(silent=True) or {}
    pid = str(body.get("painting_id") or body.get("id") or "").strip()
    liked = bool(body.get("liked", True))
    res = set_painting_like(_get_paintings_cache_dir(), painting_id=pid, liked=liked)
    return jsonify(res), (200 if res.get("ok") else 400)


def _handle_paintings_dislike():
    from oil_painting_gallery import dislike_and_delete_painting

    body = request.get_json(silent=True) or {}
    pid = str(body.get("painting_id") or body.get("id") or "").strip()
    res = dislike_and_delete_painting(_get_paintings_cache_dir(), painting_id=pid)
    return jsonify(res), (200 if res.get("ok") else 400)


def _handle_paintings_search():
    from oil_painting_gallery import search_and_fetch_paintings

    body = request.get_json(silent=True) or {}
    query = str(body.get("query") or "").strip()
    try:
        limit = max(1, min(10, int(body.get("limit", 3))))
    except Exception:
        limit = 3
    rc = rdp73e.get_runtime_config()
    with _PAINTINGS_SYNC_LOCK:
        res = search_and_fetch_paintings(
            cache_dir=_get_paintings_cache_dir(),
            query=query,
            limit=limit,
            api_channels=rc.get("api_channels"),
        )
    return jsonify(res), (200 if res.get("ok") else 400)


def _handle_paintings_display():
    from art_stylizer import load_creative_settings, normalize_creative_settings

    body = request.get_json(silent=True) or {}
    pid = str(body.get("painting_id") or body.get("id") or "").strip()
    if not pid:
        return jsonify({"error": "缺少 painting_id"}), 400
    overrides: dict = {}
    for k in ("framing_mode", "painting_enhance"):
        if body.get(k):
            overrides[k] = str(body[k]).strip()
    base_settings = load_creative_settings(_get_creative_settings_file()) or {}
    clean_creative = normalize_creative_settings({**base_settings, **overrides})
    try:
        with _RPI_73E_RANDOM_LOCK:
            meta = rdp73e.render_specific_painting_on_demand(
                painting_id=pid,
                output_root=BIN_OUTPUT_DIR,
                paintings_cache_dir=_get_paintings_cache_dir(),
                creative_settings=clean_creative,
            )
        return jsonify(meta)
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.get("/static/inktime/<key>/73e/creative")
def rpi_73e_creative_get(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    return _handle_creative_get()


@app.post("/static/inktime/<key>/73e/creative")
def rpi_73e_creative_save(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    return _handle_creative_save()


@app.get("/static/inktime/<key>/73e/creative/preview.png")
def rpi_73e_creative_preview(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    return _handle_creative_preview()


@app.get("/static/inktime/<key>/73e/creative/weather")
def rpi_73e_creative_weather(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    return _handle_creative_weather()


@app.get("/static/inktime/<key>/73e/paintings/status")
def rpi_73e_paintings_status(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    return _handle_paintings_status()


@app.get("/static/inktime/<key>/73e/paintings/list")
def rpi_73e_paintings_list(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    return _handle_paintings_list()


@app.get("/static/inktime/<key>/73e/paintings/thumb/<painting_id>.jpg")
def rpi_73e_paintings_thumb(key: str, painting_id: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    return _handle_paintings_thumb(painting_id)


@app.post("/static/inktime/<key>/73e/paintings/sync")
def rpi_73e_paintings_sync(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    return _handle_paintings_sync()


@app.post("/static/inktime/<key>/73e/paintings/like")
def rpi_73e_paintings_like(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    return _handle_paintings_like()


@app.post("/static/inktime/<key>/73e/paintings/dislike")
def rpi_73e_paintings_dislike(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    return _handle_paintings_dislike()


@app.post("/static/inktime/<key>/73e/paintings/search")
def rpi_73e_paintings_search(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    return _handle_paintings_search()


@app.post("/static/inktime/<key>/73e/paintings/display")
def rpi_73e_paintings_display(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    return _handle_paintings_display()


@app.route("/static/inktime/<key>/73e/paintings/random", methods=["POST", "GET"])
def rpi_73e_paintings_random(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    return _handle_paintings_random()


@app.get("/static/inktime/<key>/73e/paintings/preview.png")
def rpi_73e_paintings_preview(key: str):
    if key != DOWNLOAD_KEY:
        abort(404)
    return _handle_paintings_preview()


@app.get("/api/creative")
def webui_creative_get():
    _require_webui_enabled()
    return _handle_creative_get()


@app.post("/api/creative")
def webui_creative_save():
    _require_webui_enabled()
    return _handle_creative_save()


@app.get("/api/creative/preview.png")
def webui_creative_preview():
    _require_webui_enabled()
    return _handle_creative_preview()


@app.get("/api/creative/weather")
def webui_creative_weather():
    _require_webui_enabled()
    return _handle_creative_weather()


@app.get("/api/paintings/status")
def webui_paintings_status():
    _require_webui_enabled()
    return _handle_paintings_status()


@app.get("/api/paintings/list")
def webui_paintings_list():
    _require_webui_enabled()
    return _handle_paintings_list()


@app.get("/api/paintings/thumb/<painting_id>.jpg")
def webui_paintings_thumb(painting_id: str):
    _require_webui_enabled()
    return _handle_paintings_thumb(painting_id)


@app.post("/api/paintings/sync")
def webui_paintings_sync():
    _require_webui_enabled()
    return _handle_paintings_sync()


@app.post("/api/paintings/like")
def webui_paintings_like():
    _require_webui_enabled()
    return _handle_paintings_like()


@app.post("/api/paintings/dislike")
def webui_paintings_dislike():
    _require_webui_enabled()
    return _handle_paintings_dislike()


@app.post("/api/paintings/search")
def webui_paintings_search():
    _require_webui_enabled()
    return _handle_paintings_search()


@app.post("/api/paintings/display")
def webui_paintings_display():
    _require_webui_enabled()
    return _handle_paintings_display()


@app.route("/api/paintings/random", methods=["POST", "GET"])
def webui_paintings_random():
    _require_webui_enabled()
    return _handle_paintings_random()


@app.get("/api/paintings/preview.png")
def webui_paintings_preview():
    _require_webui_enabled()
    return _handle_paintings_preview()


@app.get("/files/")
@app.get("/files/<path:subpath>")
def browse(subpath: str = ""):
    _require_webui_enabled()
    try:
        p = _safe_join(BIN_OUTPUT_DIR, subpath)
    except Exception:
        abort(400)

    if p.is_file():
        return _send_static_file(p)

    if not p.exists() or not p.is_dir():
        abort(404)

    items = []
    for child in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
        name = child.name + ("/" if child.is_dir() else "")
        rel = child.relative_to(BIN_OUTPUT_DIR)
        href = "/files/" + str(rel).replace("\\", "/")
        items.append(f'<li><a href="{html.escape(href)}">{html.escape(name)}</a></li>')

    up = ""
    if p != BIN_OUTPUT_DIR:
        parent_rel = p.parent.relative_to(BIN_OUTPUT_DIR)
        up_href = "/files/" + str(parent_rel).replace("\\", "/")
        up = f'<a href="{html.escape(up_href)}">⬅ 返回上级</a><br><br>'

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>InkTime Files</title>
<style>
body {{ font-family: -apple-system,BlinkMacSystemFont,system-ui,sans-serif; padding: 24px; }}
ul {{ line-height: 1.8; }}
code {{ background:#f2f2f2; padding:2px 6px; border-radius:4px; }}
</style>
</head>
<body>
<h3>输出目录浏览</h3>
<p>当前：<code>{html.escape(str(p.relative_to(BIN_OUTPUT_DIR) if p != BIN_OUTPUT_DIR else "."))}</code></p>
{up}
<ul>
{''.join(items)}
</ul>
</body>
</html>
"""


if __name__ == "__main__":
    mimetypes.add_type("application/octet-stream", ".bin")
    print(f"[InkTime] DB: {DB_PATH}")
    print(f"[InkTime] IMAGE_DIR: {IMAGE_DIR}")
    print(f"[InkTime] OUT: {BIN_OUTPUT_DIR}")
    print(f"[InkTime] listen: {FLASK_HOST}:{FLASK_PORT}")
    print(f"[InkTime] open: http://127.0.0.1:{FLASK_PORT}/  (本机)")
    try:
        from waitress import serve as waitress_serve  # type: ignore
        print("[InkTime] WSGI: waitress (threads=8)")
        waitress_serve(app, host=FLASK_HOST, port=FLASK_PORT, threads=8)
    except ImportError:
        app.run(host=FLASK_HOST, port=FLASK_PORT, debug=False, threaded=True)