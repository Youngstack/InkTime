#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Waveshare RPi Zero PhotoPainter 本地 Web 控制台（现代化 4 分区 Web App）：
- 「画面与遥控」：实时相框画廊预览、内容源快捷切换、一键换世界油画 / 全库随机 / 切横竖屏 / 屏幕维护抽屉
- 「画廊与视觉」：世界油画展、照片风格与智能装裱、懂天气选片、文字与字体样式（4 个聚焦子标签 + 实时 E6 预览）
- 「相册与同步」：相册 AI 增量分析进度与日志、世界油画馆藏同步、Unraid 图库快捷入口
- 「设备与系统」：INA219 电池/供电、WiFi/温度、DS3231 RTC、远程日志上报与连接/定时策略配置
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from flask import Flask, Response, abort, jsonify, request, send_file

from .config_store import (
    DEFAULT_CONFIG_PATH,
    VALID_ORIENTATIONS,
    VALID_SCHEDULED_MODES,
    VALID_SELECTION_MODES,
    save_client_config,
)
from .hardware import sync_system_to_rtc
from .inktime_client import InkTimePhotoPainterClient

logger = logging.getLogger("inktime.panel")


PANEL_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>InkTime · PhotoPainter 控制台</title>
  <style>
    :root {
      --bg: #0b0e14;
      --bg-elev: #121722;
      --card: #161c28;
      --card-soft: #1c2434;
      --input: #0e131c;
      --line: rgba(255,255,255,0.08);
      --line-strong: rgba(255,255,255,0.16);
      --text: #f3f6fb;
      --muted: #8f9bb0;
      --muted-2: #667389;
      --accent: #5b9dff;
      --accent-soft: rgba(91,157,255,0.16);
      --gold: #e6ba66;
      --gold-soft: rgba(230,186,102,0.16);
      --ok: #38d39f;
      --ok-soft: rgba(56,211,159,0.15);
      --warn: #f6c453;
      --warn-soft: rgba(246,196,83,0.15);
      --danger: #f06a6a;
      --danger-soft: rgba(240,106,106,0.14);
      --radius: 16px;
      --radius-sm: 11px;
      --shadow: 0 14px 36px rgba(0,0,0,0.34);
    }
    * { box-sizing: border-box; }
    html, body { margin: 0; padding: 0; background: var(--bg); color: var(--text); }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif;
      background-image:
        radial-gradient(900px 420px at 12% -10%, rgba(91,157,255,0.10), transparent 60%),
        radial-gradient(720px 380px at 90% -12%, rgba(230,186,102,0.09), transparent 55%);
      min-height: 100vh;
      -webkit-font-smoothing: antialiased;
    }

    /* ===== Top App Shell ===== */
    .topbar {
      position: sticky; top: 0; z-index: 40;
      background: rgba(11,14,20,0.88);
      backdrop-filter: blur(14px);
      -webkit-backdrop-filter: blur(14px);
      border-bottom: 1px solid var(--line);
    }
    .topbar-inner {
      max-width: 1120px; margin: 0 auto; padding: 12px 18px 0;
    }
    .topbar-head {
      display: flex; align-items: center; justify-content: space-between;
      gap: 12px; flex-wrap: wrap; padding-bottom: 10px;
    }
    .brand {
      display: flex; align-items: center; gap: 10px;
    }
    .brand-mark {
      width: 30px; height: 30px; border-radius: 9px;
      background: linear-gradient(135deg, #2a4678, #5b9dff 55%, #e6ba66);
      display: flex; align-items: center; justify-content: center;
      font-weight: 800; font-size: 14px; color: #0b0e14; letter-spacing: -0.5px;
      box-shadow: 0 4px 14px rgba(91,157,255,0.28);
      flex: 0 0 auto;
    }
    .brand-title { font-size: 16px; font-weight: 700; letter-spacing: 0.2px; }
    .brand-sub { font-size: 11.5px; color: var(--muted); }
    .status-pills {
      display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
    }
    .pill {
      display: inline-flex; align-items: center; gap: 6px;
      font-size: 12px; font-weight: 600; padding: 4px 10px; border-radius: 999px;
      background: rgba(255,255,255,0.06); color: var(--muted);
      border: 1px solid var(--line); white-space: nowrap;
    }
    .pill.accent { background: var(--accent-soft); color: #cde2ff; border-color: rgba(91,157,255,0.34); }
    .pill.gold { background: var(--gold-soft); color: #f6dca3; border-color: rgba(230,186,102,0.38); }
    .pill.ok { background: var(--ok-soft); color: #8ef0cb; border-color: rgba(56,211,159,0.34); }
    .pill.warn { background: var(--warn-soft); color: #fae09b; border-color: rgba(246,196,83,0.36); }
    .pill.err { background: var(--danger-soft); color: #ffb4b4; border-color: rgba(240,106,106,0.36); }
    .dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; display: inline-block; }

    /* ===== Primary Navigation Tabs ===== */
    .nav-tabs {
      display: flex; gap: 6px; overflow-x: auto; scrollbar-width: none;
    }
    .nav-tabs::-webkit-scrollbar { display: none; }
    .nav-tab {
      appearance: none; background: transparent; border: none; border-bottom: 2px solid transparent;
      color: var(--muted); font-size: 14px; font-weight: 600;
      padding: 9px 14px 11px; cursor: pointer; white-space: nowrap;
      border-radius: 8px 8px 0 0; transition: color .15s, border-color .15s, background .15s;
    }
    .nav-tab:hover { color: var(--text); background: rgba(255,255,255,0.03); }
    .nav-tab.active {
      color: var(--text); border-bottom-color: var(--accent);
      background: linear-gradient(180deg, transparent, rgba(91,157,255,0.07));
    }

    /* ===== Main Workspace ===== */
    .main {
      max-width: 1120px; margin: 0 auto; padding: 18px 18px 64px;
    }
    .tab-pane { display: none; animation: fadeIn .16s ease; }
    .tab-pane.active { display: block; }
    @keyframes fadeIn { from { opacity: 0; transform: translateY(3px); } to { opacity: 1; transform: none; } }

    .grid-2-home {
      display: grid; grid-template-columns: 1.28fr 1fr; gap: 16px; align-items: start;
    }
    .grid-2-studio {
      display: grid; grid-template-columns: 1.18fr 1fr; gap: 16px; align-items: start;
    }
    .grid-2-eq {
      display: grid; grid-template-columns: repeat(2, 1fr); gap: 16px; align-items: start;
    }

    .card {
      background: var(--card); border: 1px solid var(--line);
      border-radius: var(--radius); padding: 18px; box-shadow: var(--shadow);
    }
    .card + .card { margin-top: 14px; }
    .card-head {
      display: flex; align-items: center; justify-content: space-between;
      gap: 10px; margin-bottom: 14px;
    }
    .card-title {
      font-size: 15px; font-weight: 700; color: var(--text); margin: 0;
      display: flex; align-items: center; gap: 8px;
    }
    .card-sub {
      font-size: 12.5px; color: var(--muted); margin: -8px 0 14px; line-height: 1.5;
    }
    .chip {
      font-size: 12px; font-weight: 600; padding: 3px 10px; border-radius: 999px;
      background: rgba(255,255,255,0.07); color: var(--muted); border: 1px solid var(--line);
      white-space: nowrap;
    }
    .chip.running { background: var(--accent-soft); color: #cde2ff; border-color: rgba(91,157,255,0.42); }
    .chip.ok { background: var(--ok-soft); color: #8ef0cb; border-color: rgba(56,211,159,0.38); }
    .chip.gold { background: var(--gold-soft); color: #f6dca3; border-color: rgba(230,186,102,0.42); }
    .chip.warn { background: var(--warn-soft); color: #fae09b; border-color: rgba(246,196,83,0.4); }
    .chip.err { background: var(--danger-soft); color: #ffb4b4; border-color: rgba(240,106,106,0.4); }

    /* ===== Gallery Frame Stage ===== */
    .frame-stage {
      background: radial-gradient(circle at 50% 35%, #1d2433, #0b0e14 82%);
      border: 1px solid var(--line);
      border-radius: 14px;
      padding: 16px;
      display: flex; justify-content: center; align-items: center;
      min-height: 250px;
    }
    .frame-bezel {
      background: #1b1d22;
      padding: 9px;
      border-radius: 10px;
      border: 1px solid rgba(255,255,255,0.14);
      box-shadow: 0 18px 42px rgba(0,0,0,0.6), inset 0 1px 0 rgba(255,255,255,0.08);
      max-width: 100%;
    }
    .frame-bezel img {
      display: block; max-width: 100%; max-height: 410px;
      object-fit: contain; border-radius: 4px; background: #f4f4f2;
    }
    .caption-box {
      margin-top: 14px; padding: 12px 14px; border-radius: 12px;
      background: rgba(255,255,255,0.03); border: 1px solid var(--line);
    }
    .caption-text { font-size: 15px; line-height: 1.55; color: var(--text); font-weight: 500; }
    .caption-meta { margin-top: 5px; font-size: 12.5px; color: var(--muted); line-height: 1.45; }

    /* ===== Segmented Controls & Sub-tabs ===== */
    .seg-bar {
      display: inline-flex; gap: 6px; padding: 4px;
      background: var(--bg-elev); border: 1px solid var(--line);
      border-radius: 12px; flex-wrap: wrap;
    }
    .seg-btn {
      appearance: none; border: 1px solid transparent; background: transparent;
      color: var(--muted); font-size: 13px; font-weight: 600;
      padding: 7px 13px; border-radius: 8px; cursor: pointer;
      transition: background .15s, color .15s, border-color .15s;
    }
    .seg-btn:hover { color: var(--text); background: rgba(255,255,255,0.04); }
    .seg-btn.active {
      background: var(--card-soft); color: var(--text);
      border-color: var(--line-strong); box-shadow: 0 2px 8px rgba(0,0,0,0.22);
    }
    .seg-btn.gold.active {
      background: var(--gold-soft); color: #f8e2b0; border-color: rgba(230,186,102,0.45);
    }
    .sub-pane { display: none; margin-top: 14px; animation: fadeIn .15s ease; }
    .sub-pane.active { display: block; }

    /* ===== Buttons ===== */
    button.btn {
      appearance: none; border: 1px solid var(--line-strong);
      background: var(--card-soft); color: var(--text);
      border-radius: var(--radius-sm); padding: 11px 14px;
      font-size: 13.5px; font-weight: 600; cursor: pointer;
      transition: transform .08s ease, background .15s ease, border-color .15s ease, opacity .15s ease;
      display: inline-flex; align-items: center; justify-content: center; gap: 6px;
    }
    button.btn:hover { background: #242e42; border-color: rgba(255,255,255,0.24); }
    button.btn:active { transform: scale(0.985); }
    button.btn:disabled { opacity: 0.45; cursor: not-allowed; }
    button.btn.primary {
      background: rgba(91,157,255,0.20); border-color: rgba(91,157,255,0.52); color: #e2eeff;
    }
    button.btn.primary:hover { background: rgba(91,157,255,0.28); }
    button.btn.gold {
      background: rgba(230,186,102,0.20); border-color: rgba(230,186,102,0.55); color: #fff0cb;
    }
    button.btn.gold:hover { background: rgba(230,186,102,0.28); }
    button.btn.danger {
      background: var(--danger-soft); border-color: rgba(240,106,106,0.42); color: #ffd4d4;
    }
    button.btn.ghost {
      background: rgba(255,255,255,0.03); border-color: var(--line); color: var(--muted);
    }
    button.btn.ghost:hover { color: var(--text); background: rgba(255,255,255,0.07); }
    button.btn.sm { padding: 8px 11px; font-size: 12.5px; }

    .btn-grid-2 { display: grid; grid-template-columns: repeat(2, 1fr); gap: 10px; }
    .btn-row-3 { display: grid; grid-template-columns: 1.45fr 1fr 1fr; gap: 8px; margin-top: 14px; }
    .btn-stack { display: flex; flex-direction: column; gap: 10px; }

    /* ===== Forms & Options ===== */
    .form-grid-2 { display: grid; grid-template-columns: repeat(2, 1fr); gap: 12px; }
    .form-row { margin-bottom: 12px; }
    .form-row:last-child { margin-bottom: 0; }
    .form-row label {
      display: block; font-size: 12px; font-weight: 600; color: var(--muted); margin-bottom: 5px;
    }
    .form-row input, .form-row select {
      width: 100%; padding: 9px 11px; border-radius: 10px;
      border: 1px solid var(--line-strong); background: var(--input);
      color: var(--text); font-size: 13.5px; outline: none;
    }
    .form-row input:focus, .form-row select:focus {
      border-color: rgba(91,157,255,0.65); box-shadow: 0 0 0 3px rgba(91,157,255,0.12);
    }
    .input-group { display: flex; gap: 8px; }
    .input-group input { flex: 1; }
    .check-row {
      display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
      gap: 10px; margin: 8px 0; font-size: 13px; color: var(--muted);
    }
    .check-row label { display: inline-flex; align-items: center; gap: 7px; cursor: pointer; }
    .check-row select {
      padding: 5px 8px; border-radius: 8px; border: 1px solid var(--line-strong);
      background: var(--input); color: var(--text); font-size: 12.5px;
    }
    .hint-box {
      font-size: 12.5px; color: var(--muted); line-height: 1.55;
      background: rgba(255,255,255,0.03); border: 1px solid var(--line);
      border-radius: 10px; padding: 9px 12px; margin-top: 8px;
    }

    /* ===== KPI Strip & Key-Value Lists ===== */
    .kpi-strip {
      display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 16px;
    }
    .kpi {
      background: var(--card); border: 1px solid var(--line); border-radius: 14px;
      padding: 13px 15px;
    }
    .kpi-label { font-size: 11.5px; color: var(--muted); margin-bottom: 5px; }
    .kpi-val { font-size: 19px; font-weight: 700; color: var(--text); }
    .kpi-sub { font-size: 11.5px; color: var(--muted-2); margin-top: 3px; }

    .kv { display: grid; grid-template-columns: 98px 1fr; gap: 8px 10px; font-size: 13px; line-height: 1.45; }
    .kv .k { color: var(--muted); }
    .bar-track {
      height: 8px; border-radius: 999px; background: rgba(255,255,255,0.08);
      overflow: hidden; margin-top: 10px;
    }
    .bar-fill { height: 100%; width: 0%; background: var(--ok); transition: width .3s ease; }

    /* ===== Details / Drawers / Logs / Previews ===== */
    details.drawer {
      margin-top: 14px; border-top: 1px solid var(--line); padding-top: 12px;
    }
    details.drawer summary {
      font-size: 12.5px; font-weight: 600; color: var(--muted);
      cursor: pointer; user-select: none; list-style: none;
      display: flex; align-items: center; justify-content: space-between;
    }
    details.drawer summary::-webkit-details-marker { display: none; }
    details.drawer summary::after { content: "展开 ▾"; font-size: 11.5px; color: var(--muted-2); }
    details.drawer[open] summary::after { content: "收起 ▴"; }
    .drawer-body { margin-top: 12px; }

    .log-box {
      margin: 10px 0 0; padding: 10px 12px; border-radius: 10px; background: #0a0d13;
      border: 1px solid var(--line); color: #c7d0dd;
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 11.5px; line-height: 1.5; max-height: 210px; overflow-y: auto;
      white-space: pre-wrap; word-break: break-all;
    }
    .alert-banner {
      display: none; margin-bottom: 14px; padding: 11px 14px; border-radius: 12px;
      background: var(--warn-soft); border: 1px solid rgba(246,196,83,0.42);
      color: #fbe3a3; font-size: 13px; line-height: 1.5;
    }

    .typo-preview-wrap {
      background: #e9e9e6; border-radius: 10px; overflow-x: auto; border: 1px solid var(--line);
      padding: 8px; margin-bottom: 10px; min-height: 86px;
      display: flex; align-items: center; justify-content: center;
    }
    .typo-preview-wrap img {
      display: block; max-width: 100%; height: auto; image-rendering: pixelated; border-radius: 4px;
    }
    .typo-preview-wrap.zoom2 img { max-width: none; }

    .sample-tags { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }
    .sample-tag {
      font-size: 11.5px; padding: 4px 9px; border-radius: 999px;
      background: rgba(230,186,102,0.10); border: 1px solid rgba(230,186,102,0.28);
      color: #f3dba4; cursor: pointer;
    }
    .sample-tag:hover { background: rgba(230,186,102,0.20); }

    .source-pills {
      display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; margin-top: 12px;
    }
    .source-pill {
      appearance: none; border: 1px solid var(--line); background: rgba(255,255,255,0.03);
      color: var(--muted); border-radius: 11px; padding: 9px 10px;
      font-size: 12.5px; font-weight: 600; cursor: pointer; text-align: center;
      transition: all .15s ease;
    }
    .source-pill:hover { border-color: var(--line-strong); color: var(--text); }
    .source-pill.active {
      background: var(--accent-soft); border-color: rgba(91,157,255,0.52); color: #e2eeff;
    }
    .source-pill.paintings.active {
      background: var(--gold-soft); border-color: rgba(230,186,102,0.55); color: #fff0cb;
    }

    .home-oil-feedback {
      display: none; gap: 8px; margin-top: 10px;
      grid-template-columns: 1fr 1.2fr;
    }
    .home-oil-feedback.visible { display: grid; }
    button.btn.liked {
      background: rgba(240,106,106,0.22); border-color: rgba(240,106,106,0.58); color: #ffd9de;
    }
    .oil-search-bar {
      display: flex; gap: 8px; margin-bottom: 10px;
    }
    .oil-search-bar input {
      flex: 1; padding: 10px 12px; border-radius: 10px;
      border: 1px solid var(--line-strong); background: var(--input);
      color: var(--text); font-size: 13.5px; outline: none;
    }
    .oil-search-bar input:focus {
      border-color: rgba(230,186,102,0.65); box-shadow: 0 0 0 3px rgba(230,186,102,0.12);
    }
    .oil-gallery-toolbar {
      display: flex; justify-content: space-between; align-items: center;
      flex-wrap: wrap; gap: 10px; margin: 14px 0 12px;
      padding-top: 14px; border-top: 1px solid var(--line);
    }
    .oil-gallery-grid {
      display: grid; grid-template-columns: repeat(auto-fill, minmax(225px, 1fr));
      gap: 12px;
    }
    .oil-card {
      background: var(--bg-elev); border: 1px solid var(--line); border-radius: 13px;
      overflow: hidden; display: flex; flex-direction: column;
      transition: border-color .15s ease, transform .12s ease;
    }
    .oil-card:hover { border-color: var(--line-strong); }
    .oil-card.is-liked { border-color: rgba(240,106,106,0.42); }
    .oil-thumb-box {
      position: relative; width: 100%; height: 146px; background: #090c11;
      display: flex; align-items: center; justify-content: center; overflow: hidden;
      cursor: pointer;
    }
    .oil-thumb-box img {
      width: 100%; height: 100%; object-fit: cover; display: block;
    }
    .oil-thumb-badge {
      position: absolute; top: 8px; right: 8px;
      font-size: 11px; font-weight: 700; padding: 2px 8px; border-radius: 999px;
      background: rgba(11,14,20,0.78); color: #f6dca3; border: 1px solid rgba(230,186,102,0.4);
    }
    .oil-card-body {
      padding: 11px 12px 12px; display: flex; flex-direction: column; flex: 1;
    }
    .oil-card-title { font-size: 13.5px; font-weight: 700; color: var(--text); line-height: 1.35; }
    .oil-card-meta { font-size: 11.5px; color: var(--muted); margin-top: 3px; }
    .oil-card-desc {
      font-size: 11.5px; color: var(--muted-2); margin-top: 6px; line-height: 1.45;
      display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
      flex: 1;
    }
    .oil-card-actions {
      display: grid; grid-template-columns: 1fr 1fr 0.9fr; gap: 6px; margin-top: 10px;
    }
    .oil-card-actions button.btn { padding: 7px 6px; font-size: 12px; border-radius: 8px; }

    .toast {
      position: fixed; left: 50%; bottom: 22px; transform: translateX(-50%);
      background: #1c2536; color: #fff; border: 1px solid rgba(255,255,255,0.18);
      padding: 10px 18px; border-radius: 999px; font-size: 13px; display: none; z-index: 99;
      box-shadow: 0 12px 32px rgba(0,0,0,0.52); max-width: 92vw; text-align: center;
    }

    @media (max-width: 900px) {
      .grid-2-home, .grid-2-studio, .grid-2-eq { grid-template-columns: 1fr; }
      .kpi-strip { grid-template-columns: repeat(2, 1fr); }
    }
    @media (max-width: 520px) {
      .topbar-inner { padding: 10px 12px 0; }
      .main { padding: 14px 12px 60px; }
      .card { padding: 14px; }
      .btn-grid-2, .form-grid-2, .btn-row-3, .source-pills, .home-oil-feedback { grid-template-columns: 1fr; }
      .oil-search-bar { flex-direction: column; }
    }
  </style>
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <div class="topbar-head">
        <div class="brand">
          <div class="brand-mark">IT</div>
          <div>
            <div class="brand-title">InkTime · PhotoPainter</div>
            <div class="brand-sub">7.3" Spectra 6 彩色墨水屏数字画框</div>
          </div>
        </div>
        <div class="status-pills">
          <span class="pill accent" id="orientBadge">加载中...</span>
          <span class="pill" id="topBatteryPill">电量 --</span>
          <span class="pill" id="topServerPill"><span class="dot"></span> 服务端检测中</span>
        </div>
      </div>

      <nav class="nav-tabs" role="tablist" aria-label="主功能导航">
        <button class="nav-tab active" data-tab="home" onclick="switchTab('home')">画面与遥控</button>
        <button class="nav-tab" data-tab="studio" onclick="switchTab('studio')">画廊与视觉</button>
        <button class="nav-tab" data-tab="library" onclick="switchTab('library')">相册与同步</button>
        <button class="nav-tab" data-tab="device" onclick="switchTab('device')">设备与系统</button>
      </nav>
    </div>
  </header>

  <main class="main">
    <!-- ==================== TAB 1: 画面与遥控 ==================== -->
    <section class="tab-pane active" id="tab-home">
      <div class="grid-2-home">
        <div class="card">
          <div class="card-head">
            <h2 class="card-title">当前屏幕画面</h2>
            <span class="chip" id="homeSourceChip">--</span>
          </div>
          <div class="frame-stage">
            <div class="frame-bezel">
              <img id="previewImg" src="/api/preview.png" alt="当前屏幕预览" onerror="this.style.display='none';" />
            </div>
          </div>
          <div class="caption-box">
            <div class="caption-text" id="photoCaption">尚未刷新照片</div>
            <div class="caption-meta" id="photoMeta"></div>
            <div class="home-oil-feedback" id="homeOilFeedback">
              <button type="button" class="btn sm" id="btnHomeLike" onclick="toggleHomePaintingLike()">❤️ 喜欢这幅</button>
              <button type="button" class="btn sm danger" id="btnHomeDislike" onclick="dislikeHomePaintingAndNext()">👎 不喜欢并删除（换下一幅）</button>
            </div>
          </div>
          <div class="source-pills" aria-label="内容源快捷切换">
            <button type="button" class="source-pill" id="srcPillPhotos" onclick="quickSwitchSource('photos')">我的个人相册</button>
            <button type="button" class="source-pill paintings" id="srcPillPaintings" onclick="quickSwitchSource('paintings')">世界名画 · 油画展</button>
            <button type="button" class="source-pill" id="srcPillMixed" onclick="quickSwitchSource('mixed')">相册 + 油画混播</button>
          </div>
        </div>

        <div class="card">
          <div class="card-head">
            <h2 class="card-title">相框遥控</h2>
            <span class="chip">刷屏约 12 秒</span>
          </div>
          <p class="card-sub">常用换图与方向切换集中在这里，刷屏完成后预览会自动同步。</p>

          <div class="btn-grid-2">
            <button class="btn gold" id="btnPaintingRandom" onclick="runPaintingRandom()">换一幅世界油画</button>
            <button class="btn primary" id="btnRandom" onclick="runAction('/api/random')">全库随机换一张</button>
            <button class="btn primary" id="btnToggleOrient" style="grid-column:1 / -1;" onclick="runAction('/api/toggle-orientation')">一键切换横/竖屏</button>
            <button class="btn" id="btnNext" onclick="runAction('/api/next')">换下一张今日精选</button>
            <button class="btn" id="btnRefresh" onclick="runAction('/api/refresh')">强制刷新今日精选</button>
          </div>

          <details class="drawer">
            <summary>屏幕与硬件维护（翻转 / RTC / 清屏）</summary>
            <div class="drawer-body btn-stack">
              <div class="btn-grid-2">
                <button class="btn sm" id="btnRotate180" onclick="runAction('/api/toggle-rotate180')">翻转 180°</button>
                <button class="btn sm" id="btnRtcSync" onclick="runAction('/api/rtc/sync')">同步系统时间到 RTC</button>
              </div>
              <button class="btn sm danger" id="btnClear" onclick="if(confirm('确认清屏刷白？')) runAction('/api/clear')">清屏保养（刷白）</button>
            </div>
          </details>
        </div>
      </div>
    </section>

    <!-- ==================== TAB 2: 画廊与视觉 ==================== -->
    <section class="tab-pane" id="tab-studio">
      <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px;">
        <div class="seg-bar" role="tablist" aria-label="视觉工坊子分区">
          <button class="seg-btn gold active" data-sub="oil" onclick="switchSubTab('oil')">世界油画展</button>
          <button class="seg-btn" data-sub="art" onclick="switchSubTab('art')">照片风格与构图</button>
          <button class="seg-btn" data-sub="weather" onclick="switchSubTab('weather')">懂天气选片</button>
          <button class="seg-btn" data-sub="typo" onclick="switchSubTab('typo')">文字与字体</button>
        </div>
        <span class="chip" id="creativeChip">加载中...</span>
      </div>

      <!-- Sub-tab 2.1: 世界油画展 -->
      <div class="sub-pane active" id="sub-oil">
        <div class="grid-2-studio">
          <div class="card">
            <div class="card-head">
              <h2 class="card-title">油画展 E6 实机效果预览</h2>
              <span class="chip gold" id="oilCacheChip">馆藏检测中...</span>
            </div>
            <div class="frame-stage" style="min-height:220px;">
              <div class="frame-bezel">
                <img id="oilPreviewImg" alt="世界油画 E6 预览" style="image-rendering:pixelated;" onerror="this.style.display='none';" />
              </div>
            </div>
            <div class="hint-box" id="oilPreviewHint">
              自动从芝加哥艺术博物馆 / 纽约大都会博物馆拉取 CC0 公有领域油画真迹，针对 6 色墨水屏做暗部提亮与笔触优化，并在底栏展示画名、画家、年代与简短中文导览。
            </div>
            <div class="sample-tags" id="oilSampleTags"></div>
          </div>

          <div class="card">
            <div class="card-head">
              <h2 class="card-title">油画策展与智能装裱</h2>
              <button class="btn sm ghost" id="btnOilSyncQuick" onclick="syncPaintings(8, false)">缓存名画库</button>
            </div>
            <div class="form-row">
              <label>每日内容源模式</label>
              <select id="creativeDisplaySource" onchange="onCreativeChange(false)"></select>
            </div>
            <div class="form-grid-2">
              <div class="form-row">
                <label>油画流派偏好</label>
                <select id="creativePaintingGenre" onchange="onOilPreviewChange()"></select>
              </div>
              <div class="form-row">
                <label>油画 E6 显色优化</label>
                <select id="creativePaintingEnhance" onchange="onOilPreviewChange()">
                  <option value="light">柔和原味（更接近古典画布）</option>
                  <option value="medium" selected>均衡油彩（推荐·层次清晰）</option>
                  <option value="strong">浓郁厚涂（更鲜明饱满）</option>
                </select>
              </div>
            </div>
            <div class="form-row">
              <label>构图与装裱方式（油画与个人照片通用，告别生硬裁切）</label>
              <select id="creativeFramingMode" onchange="onFramingChange('oil')"></select>
            </div>
            <div class="hint-box" id="framingDescBox"></div>

            <div class="btn-row-3">
              <button class="btn gold" id="btnOilApply" onclick="saveCreative(true)">保存并刷上相框</button>
              <button class="btn primary" id="btnOilNextNow" onclick="runPaintingRandom()">换一幅油画</button>
              <button class="btn" id="btnOilSaveOnly" onclick="saveCreative(false)">仅保存</button>
            </div>
          </div>
        </div>

        <!-- 按名称搜索拉取 + 喜欢 / 不喜欢即删除 策展画廊 -->
        <div class="card" style="margin-top:16px;" id="oilCurationCard">
          <div class="card-head">
            <h2 class="card-title">搜名画拉取 &amp; 我的油画策展（喜欢 / 不喜欢即删除）</h2>
            <span class="chip" id="oilPrefSummary">加载中...</span>
          </div>
          <p class="card-sub">输入任意中文或英文油画名/画家名，即可从芝加哥与大都会博物馆实时拉取高清公有领域油画并生成中文导览；点 ❤️ 喜欢优先展示，点 🗑️ 不喜欢立即删除且永久不再拉取。</p>

          <div class="oil-search-bar">
            <input id="oilSearchInput" type="text" placeholder="输入油画名或画家（如：星月夜 / 莫奈 睡莲 / 向日葵 / 透纳 海景）" onkeydown="if(event.key==='Enter') searchPaintings()" />
            <button class="btn gold" id="btnOilSearch" onclick="searchPaintings()">搜索并拉取油画</button>
          </div>
          <div class="sample-tags" style="margin-top:0;">
            <span class="sample-tag" onclick="searchPaintings('星月夜')">星月夜</span>
            <span class="sample-tag" onclick="searchPaintings('向日葵')">向日葵</span>
            <span class="sample-tag" onclick="searchPaintings('莫奈 睡莲')">莫奈 睡莲</span>
            <span class="sample-tag" onclick="searchPaintings('透纳 海景')">透纳 海景</span>
            <span class="sample-tag" onclick="searchPaintings('塞尚 圣维克多山')">塞尚 圣维克多山</span>
            <span class="sample-tag" onclick="searchPaintings('康定斯基')">康定斯基</span>
          </div>

          <div class="oil-gallery-toolbar">
            <div class="seg-bar" role="tablist" aria-label="油画筛选">
              <button type="button" class="seg-btn active" id="oilFilterAll" onclick="loadOilGallery('all')">全部已缓存</button>
              <button type="button" class="seg-btn" id="oilFilterLiked" onclick="loadOilGallery('liked')">❤️ 我喜欢的</button>
            </div>
            <div style="display:flex; gap:8px;">
              <button type="button" class="btn sm" id="btnOilDiscoverInline" onclick="syncPaintings(3, true)">再淘 3 幅新油画</button>
              <button type="button" class="btn sm ghost" onclick="loadOilGallery()">刷新画廊</button>
            </div>
          </div>
          <div class="oil-gallery-grid" id="oilGalleryGrid">
            <div class="hint-box" style="grid-column:1 / -1;">正在加载本地油画馆藏...</div>
          </div>
        </div>
      </div>

      <!-- Sub-tab 2.2: 照片风格与构图 -->
      <div class="sub-pane" id="sub-art">
        <div class="grid-2-studio">
          <div class="card">
            <div class="card-head">
              <h2 class="card-title">照片风格与装裱实时预览</h2>
              <span class="chip" id="artStyleChip">原图</span>
            </div>
            <div class="frame-stage" style="min-height:220px;">
              <div class="frame-bezel">
                <img id="creativePreviewImg" alt="艺术风格与构图效果预览" style="image-rendering:pixelated;" onerror="this.style.display='none';" />
              </div>
            </div>
            <div class="hint-box" id="creativePreviewHint">切换构图装裱或艺术风格即刻预览 6 色墨水屏真实效果（预览走本地零费用）。</div>
          </div>

          <div class="card">
            <div class="card-head">
              <h2 class="card-title">个人照片重绘与防硬切设置</h2>
            </div>
            <div class="form-row">
              <label>构图与装裱方式（解决浮世绘/漫画/竖照生硬裁切）</label>
              <select id="creativeFramingModeArt" onchange="onFramingChange('art')"></select>
            </div>
            <div class="form-grid-2">
              <div class="form-row">
                <label>画面艺术风格</label>
                <select id="creativeStyle" onchange="onCreativeChange(true)"></select>
              </div>
              <div class="form-row" id="creativeIntensityRow">
                <label>风格浓郁度</label>
                <select id="creativeIntensity" onchange="onCreativeChange(true)"></select>
              </div>
              <div class="form-row" id="creativeEngineRow">
                <label>重绘引擎</label>
                <select id="creativeEngine" onchange="onCreativeChange(false)"></select>
              </div>
              <div class="form-row" id="creativeAiLimitRow" style="display:none;">
                <label>每日 AI 重绘上限</label>
                <select id="creativeAiLimit">
                  <option value="1">每天最多 1 张</option>
                  <option value="2" selected>每天最多 2 张（推荐）</option>
                  <option value="4">每天最多 4 张</option>
                  <option value="6">每天最多 6 张</option>
                </select>
              </div>
            </div>
            <div class="check-row" id="creativeSealRow" style="display:none;">
              <label><input type="checkbox" id="chkUkiyoeSeal" checked onchange="onCreativeChange(true)" /> 浮世绘右下角加盖朱红落款小印</label>
            </div>
            <div class="hint-box" id="creativeArtDesc"></div>

            <div class="btn-row-3">
              <button class="btn primary" id="btnCreativeApply" onclick="saveCreative(true)">保存并刷上相框</button>
              <button class="btn" id="btnCreativeSaveOnly" onclick="saveCreative(false)">仅保存配置</button>
              <button class="btn ghost" id="btnCreativeReset" onclick="resetCreative()">恢复原图默认</button>
            </div>
          </div>
        </div>
      </div>

      <!-- Sub-tab 2.3: 懂天气选片 -->
      <div class="sub-pane" id="sub-weather">
        <div class="card" style="max-width:760px;">
          <div class="card-head">
            <h2 class="card-title">懂天气选片（根据实时天气挑最应景的照片）</h2>
            <span class="chip ok" id="weatherLiveBadge">未启用</span>
          </div>
          <p class="card-sub">接入免 API Key 的 Open-Meteo 实时天气，结合照片画面语义（雨天 / 晴朗海边 / 居家暖光等）挑选当日最应景的个人照片。</p>

          <div class="check-row" style="margin-bottom:14px;">
            <label style="color:var(--text); font-weight:600; font-size:14px;">
              <input type="checkbox" id="chkWeatherEnabled" onchange="onCreativeChange(true)" /> 开启「懂天气选片」
            </label>
          </div>

          <div id="weatherConfigBox" style="display:none;">
            <div class="form-grid-2">
              <div class="form-row">
                <label>所在城市（免费免 Key 实时天气）</label>
                <div class="input-group">
                  <input id="creativeWeatherCity" placeholder="例如：上海 / 北京 / 深圳" />
                  <button type="button" class="btn sm" id="btnTestWeather" onclick="probeWeather()">测天气</button>
                </div>
              </div>
              <div class="form-row">
                <label>选片策展方式</label>
                <select id="creativeWeatherMode"></select>
              </div>
            </div>
            <div class="check-row">
              <label><input type="checkbox" id="chkWeatherBadge" checked onchange="onCreativeChange(true)" /> 在个人照片底部日期旁附带今日天气（如 2025.3.22 · 上海 小雨 11°C）</label>
            </div>
            <div class="hint-box" id="weatherSummaryDesc">开启并保存后，每日渲染将根据当日天气自动挑选最契合氛围的照片。</div>
          </div>

          <div class="btn-row-3">
            <button class="btn primary" id="btnWeatherApply" onclick="saveCreative(true)">保存并刷上相框</button>
            <button class="btn" id="btnWeatherSaveOnly" onclick="saveCreative(false)">仅保存配置</button>
            <button class="btn ghost" onclick="resetCreative()">恢复默认</button>
          </div>
        </div>
      </div>

      <!-- Sub-tab 2.4: 文字与字体样式 -->
      <div class="sub-pane" id="sub-typo">
        <div class="card" id="typoCard">
          <div class="card-head">
            <h2 class="card-title">文字与字体样式（实时预览）</h2>
            <span class="chip" id="typoChip">加载中...</span>
          </div>
          <div class="typo-preview-wrap" id="typoPreviewWrap">
            <img id="typoPreviewImg" alt="底部文字效果预览" onerror="this.style.display='none';" />
          </div>
          <div class="check-row" style="margin: 0 0 12px;">
            <label><input type="checkbox" id="chkTypoZoom2" onchange="updateTypoPreview()" /> 放大 2 倍看笔画细节（左右可拖动）</label>
            <span id="typoPreviewHint" style="font-size:12px;">调整下方选项即刻预览</span>
          </div>
          <div class="form-grid-2">
            <div class="form-row">
              <label>显示清晰度风格</label>
              <select id="typoStyle" onchange="onTypoStyleChange()"></select>
            </div>
            <div class="form-row" id="typoWeightRow">
              <label>笔画深浅 / 粗细</label>
              <select id="typoWeight" onchange="updateTypoPreview()"></select>
            </div>
            <div class="form-row">
              <label>文字大小</label>
              <select id="typoSize" onchange="updateTypoPreview()"></select>
            </div>
            <div class="form-row">
              <label>日期文字颜色</label>
              <select id="typoDateColor" onchange="updateTypoPreview()"></select>
            </div>
            <div class="form-row">
              <label>正文字体</label>
              <select id="typoCaptionFont" onchange="updateTypoPreview()"></select>
            </div>
            <div class="form-row">
              <label>日期与地点字体</label>
              <select id="typoMetaFont" onchange="updateTypoPreview()"></select>
            </div>
          </div>
          <div class="hint-box" id="typoStyleDesc"></div>
          <div class="btn-row-3">
            <button class="btn primary" id="btnTypoApply" onclick="saveTypography(true)">保存并刷上相框</button>
            <button class="btn" id="btnTypoSaveOnly" onclick="saveTypography(false)">仅保存配置</button>
            <button class="btn ghost" id="btnTypoReset" onclick="resetTypography()">恢复旧版默认</button>
          </div>
        </div>
      </div>
    </section>

    <!-- ==================== TAB 3: 相册与同步 ==================== -->
    <section class="tab-pane" id="tab-library">
      <div class="kpi-strip">
        <div class="kpi">
          <div class="kpi-label">已入库个人照片</div>
          <div class="kpi-val" id="kpiPhotos">--</div>
          <div class="kpi-sub">Unraid SQLite 评分库</div>
        </div>
        <div class="kpi">
          <div class="kpi-label">已缓存世界油画</div>
          <div class="kpi-val" id="kpiPaintings">--</div>
          <div class="kpi-sub">本地离线秒出图</div>
        </div>
        <div class="kpi">
          <div class="kpi-label">最近每日渲染</div>
          <div class="kpi-val" id="kpiDailyCount" style="font-size:15px;">--</div>
          <div class="kpi-sub" id="kpiDailyTime">--</div>
        </div>
        <div class="kpi">
          <div class="kpi-label">Unraid 服务端</div>
          <div class="kpi-val" id="kpiServerState" style="font-size:15px;">检测中</div>
          <div class="kpi-sub" id="kpiProxyState">--</div>
        </div>
      </div>

      <div class="grid-2-eq">
        <div class="card" id="analyzeCard">
          <div class="card-head">
            <h2 class="card-title">个人相册 AI 分析（Unraid 服务端）</h2>
            <span class="chip" id="analyzeChip">检查中...</span>
          </div>
          <div class="kv">
            <div class="k">当前阶段</div><div id="analyzePhase">--</div>
            <div class="k">入库进度</div><div id="analyzeProgress">--</div>
            <div class="k">最新照片</div><div id="analyzeFile">--</div>
          </div>
          <div class="bar-track"><div class="bar-fill" id="analyzeBar"></div></div>
          <div class="check-row" style="margin:12px 0;">
            <label><input type="checkbox" id="chkAutoRender" checked /> 分析完成后自动刷新今日 6 色渲染</label>
            <label>并发
              <select id="selAnalyzeConc">
                <option value="1">1 线程</option>
                <option value="2" selected>2 线程（推荐）</option>
                <option value="4">4 线程</option>
              </select>
            </label>
          </div>
          <div class="btn-grid-2">
            <button class="btn primary" id="btnAnalyzeStart" onclick="startAnalyze()">扫描并分析新照片</button>
            <button class="btn danger" id="btnAnalyzeCancel" onclick="cancelAnalyze()" disabled>停止分析任务</button>
          </div>
          <details class="drawer">
            <summary>查看服务端实时分析日志</summary>
            <pre class="log-box" id="analyzeLogs">暂无日志</pre>
          </details>
        </div>

        <div class="card">
          <div class="card-head">
            <h2 class="card-title">世界油画馆藏缓存</h2>
            <span class="chip gold" id="libOilChip">读取中...</span>
          </div>
          <p class="card-sub">拉取一次高清油画到本地 Unraid 后即可永久离线快速渲染，无需每次重新联网。</p>
          <div class="kv">
            <div class="k">馆藏进度</div><div id="libOilProgress">--</div>
            <div class="k">图片来源</div><div>芝加哥艺术博物馆 (AIC) · 纽约大都会博物馆 (Met) CC0</div>
          </div>
          <div class="bar-track"><div class="bar-fill" id="libOilBar" style="background:var(--gold);"></div></div>
          <div class="btn-grid-2" style="margin-top:14px;">
            <button class="btn gold" id="btnSyncCurated" onclick="syncPaintings(8, false)">批量缓存精选油画 (+8 幅)</button>
            <button class="btn" id="btnDiscoverPaintings" onclick="syncPaintings(4, true)">发现更多馆藏油画 (AIC)</button>
          </div>
          <div style="margin-top:12px;">
            <button class="btn ghost sm" style="width:100%;" onclick="openReviewPage()">打开 Unraid 照片库审核页 (/review)</button>
          </div>
        </div>
      </div>
    </section>

    <!-- ==================== TAB 4: 设备与系统 ==================== -->
    <section class="tab-pane" id="tab-device">
      <div class="alert-banner" id="healthAlert"></div>

      <div class="grid-2-eq">
        <div class="card">
          <div class="card-head">
            <h2 class="card-title">硬件、网络与服务端健康状态</h2>
            <span class="chip" id="serverChip">服务端检测中...</span>
          </div>
          <div class="kv">
            <div class="k">电池电量</div><div id="upsPercent">--</div>
            <div class="k">电压 / 电流</div><div id="upsDetail">--</div>
            <div class="k">WiFi / 系统</div><div id="sysHealth">--</div>
            <div class="k">RTC 时钟</div><div id="rtcDetail">--</div>
            <div class="k">服务端渲染</div><div id="serverRender">--</div>
            <div class="k">最近刷新</div><div id="lastRefresh">--</div>
          </div>
          <div class="bar-track"><div class="bar-fill" id="upsBar"></div></div>
          <div class="btn-grid-2" style="margin-top:14px;">
            <button class="btn sm" id="btnUploadLogs" onclick="uploadLogs()">上报诊断日志到服务端</button>
            <button class="btn sm" id="btnOpenDeviceCenter" onclick="openDeviceCenter()">打开服务端日志中心</button>
          </div>
        </div>

        <div class="card">
          <div class="card-head">
            <h2 class="card-title">连接与定时策略</h2>
          </div>
          <div class="form-row">
            <label>InkTime 服务端地址（例如 http://192.168.1.109:8765）</label>
            <input id="cfgServerUrl" type="text" />
          </div>
          <div class="form-row">
            <label>下载口令（DOWNLOAD_KEY，默认隐藏防截图泄露）</label>
            <div class="input-group">
              <input id="cfgKey" type="password" autocomplete="off" />
              <button type="button" class="btn sm" id="btnToggleKey" onclick="toggleKeyVisibility()">显示</button>
            </div>
          </div>
          <div class="form-row">
            <label>每日定时自动刷新策略（08:00 &amp; 开机）</label>
            <select id="cfgScheduledMode">
              <option value="daily">今日精选（遵循「画廊与视觉」中设置的内容源）</option>
              <option value="random">全库随机（每天自动从个人相册抽近期未看过的新照片）</option>
            </select>
          </div>
          <div class="form-row">
            <label>今日精选轮播方式</label>
            <select id="cfgSelection">
              <option value="random">随机挑选（避免连续重复）</option>
              <option value="sequential">按顺序轮播</option>
            </select>
          </div>
          <div class="check-row" style="margin: 6px 0 12px;">
            <label><input type="checkbox" id="chkLowBattSkip" checked /> 电池放电达低电阈值时自动跳过刷屏（防止欠压重启循环）</label>
          </div>
          <button class="btn primary" style="width:100%;" onclick="saveConfig()">保存配置</button>
        </div>
      </div>
    </section>
  </main>

  <div class="toast" id="toast"></div>

  <script>
    // ========== Tab & Sub-Tab Navigation ==========
    let __activeTab = 'home';
    let __activeSubTab = 'oil';
    let __currentOrientation = 'landscape';

    function switchTab(tabId) {
      __activeTab = tabId;
      document.querySelectorAll('.nav-tab').forEach(b => b.classList.toggle('active', b.dataset.tab === tabId));
      document.querySelectorAll('.tab-pane').forEach(p => p.classList.toggle('active', p.id === 'tab-' + tabId));
      try { localStorage.setItem('inktime_tab', tabId); } catch (e) {}
      if (tabId === 'studio') {
        if (__activeSubTab === 'oil') updateOilPreview();
        else if (__activeSubTab === 'art') updateCreativePreview();
        else if (__activeSubTab === 'typo') updateTypoPreview();
      } else if (tabId === 'library') {
        pollAnalyzeStatus();
        loadPaintingsStatus();
      }
      if (tabId === 'studio' && __activeSubTab === 'oil') {
        loadOilGallery();
      }
    }

    function switchSubTab(subId) {
      __activeSubTab = subId;
      document.querySelectorAll('.seg-btn[data-sub]').forEach(b => b.classList.toggle('active', b.dataset.sub === subId));
      document.querySelectorAll('.sub-pane').forEach(p => p.classList.toggle('active', p.id === 'sub-' + subId));
      try { localStorage.setItem('inktime_subtab', subId); } catch (e) {}
      if (subId === 'oil') { updateOilPreview(); loadOilGallery(); }
      else if (subId === 'art') updateCreativePreview();
      else if (subId === 'typo') updateTypoPreview();
    }

    function showToast(msg, ms=2800) {
      const t = document.getElementById('toast');
      t.textContent = msg;
      t.style.display = 'block';
      clearTimeout(window.__toastTimer);
      window.__toastTimer = setTimeout(() => { t.style.display = 'none'; }, ms);
    }

    function setButtonsDisabled(disabled) {
      document.querySelectorAll('#btnPaintingRandom,#btnRandom,#btnToggleOrient,#btnNext,#btnRefresh,#btnRotate180,#btnRtcSync,#btnClear,#btnOilNextNow')
        .forEach(b => b.disabled = disabled);
    }

    let __currentPaintingId = '';
    let __currentPaintingTitle = '';
    let __currentPaintingLiked = false;

    function _renderHomeOilFeedback() {
      const box = document.getElementById('homeOilFeedback');
      const likeBtn = document.getElementById('btnHomeLike');
      if (!box || !likeBtn) return;
      if (__currentPaintingId) {
        box.classList.add('visible');
        likeBtn.classList.toggle('liked', __currentPaintingLiked);
        likeBtn.textContent = __currentPaintingLiked ? '❤️ 已喜欢（点击取消）' : '🤍 喜欢这幅';
      } else {
        box.classList.remove('visible');
      }
    }

    // ========== Status & Hardware Telemetry ==========
    async function loadStatus() {
      try {
        const res = await fetch('/api/status');
        const data = await res.json();
        __currentOrientation = data.orientation || 'landscape';
        const isLand = __currentOrientation === 'landscape';
        const rotTxt = data.rotate_180 ? ' · 180°' : '';
        document.getElementById('orientBadge').textContent =
          (isLand ? '横屏 800×480' : '竖屏 480×800') + rotTxt + (data.simulate ? ' · 仿真' : '');
        document.getElementById('btnToggleOrient').textContent =
          isLand ? '一键切换横/竖屏（当前横屏 → 竖屏）' : '一键切换横/竖屏（当前竖屏 → 横屏）';
        document.getElementById('btnRotate180').textContent =
          data.rotate_180 ? '取消 180° 翻转' : '翻转 180°';

        const st = data.state || {};
        const pm = st.last_photo_meta || {};
        document.getElementById('photoCaption').textContent = pm.side || '（暂无画面文案）';
        const metaParts = [];
        const srcChip = document.getElementById('homeSourceChip');
        if (pm.is_painting) {
          if (pm.date) metaParts.push(pm.date);
          if (pm.city) metaParts.push(pm.city);
          srcChip.textContent = '世界名画 · 油画展';
          srcChip.className = 'chip gold';
          __currentPaintingId = pm.painting_id || (pm.photo_id || '').replace(/^oil_/, '');
          __currentPaintingTitle = pm.title_zh || pm.date || __currentPaintingId;
          __currentPaintingLiked = !!pm.liked;
        } else {
          __currentPaintingId = '';
          __currentPaintingTitle = '';
          __currentPaintingLiked = false;
          if (pm.date) metaParts.push('拍摄：' + pm.date);
          if (pm.city) metaParts.push('地点：' + pm.city);
          if (st.last_mode === 'random') {
            const total = pm.total_library ? ('（全库 ' + pm.total_library + ' 张）') : '';
            metaParts.push('来源：全库随机' + total);
            srcChip.textContent = '全库随机';
            srcChip.className = 'chip running';
          } else {
            if (st.last_index !== undefined) metaParts.push('今日序号：#' + st.last_index);
            if (st.last_source) metaParts.push('来源：' + (st.last_source === 'server' ? '今日精选' : '本地缓存'));
            srcChip.textContent = '今日精选';
            srcChip.className = 'chip ok';
          }
        }
        _renderHomeOilFeedback();
        document.getElementById('photoMeta').textContent = metaParts.join(' · ');
        document.getElementById('lastRefresh').textContent = st.last_refresh_at || '暂无记录';

        const img = document.getElementById('previewImg');
        img.style.display = 'block';
        img.src = '/api/preview.png?t=' + Date.now();

        const ups = data.ups || {};
        const battPill = document.getElementById('topBatteryPill');
        if (ups.available) {
          const pct = Math.max(0, Math.min(100, Number(ups.percent || 0)));
          const stateMap = { charging: '充电中', external_full: '外接供电', discharging: '电池放电' };
          const chg = stateMap[ups.power_state] || (ups.is_charging ? '充电中' : '电池放电');
          document.getElementById('upsPercent').textContent = pct.toFixed(1) + '%（' + chg + '）';
          document.getElementById('upsDetail').textContent =
            Number(ups.bus_voltage_v || 0).toFixed(2) + ' V · ' +
            Number(ups.current_ma || 0).toFixed(0) + ' mA · ' +
            Number(ups.power_w || 0).toFixed(2) + ' W';
          const bar = document.getElementById('upsBar');
          bar.style.width = pct + '%';
          bar.style.background = pct <= 15 ? 'var(--danger)' : (pct <= 35 ? 'var(--warn)' : 'var(--ok)');
          battPill.textContent = '电量 ' + pct.toFixed(0) + '% · ' + chg;
          battPill.className = 'pill ' + (pct <= 15 ? 'err' : (pct <= 35 ? 'warn' : 'ok'));
        } else {
          document.getElementById('upsPercent').textContent = '不可用（' + (ups.error || '未检测到 I2C') + '）';
          document.getElementById('upsDetail').textContent = '--';
          battPill.textContent = '外接电源';
          battPill.className = 'pill';
        }

        const sys = data.system || {};
        const sysParts = [];
        if (sys.wifi_ssid) sysParts.push('WiFi: ' + sys.wifi_ssid);
        if (sys.wifi_signal_dbm !== null && sys.wifi_signal_dbm !== undefined) sysParts.push(sys.wifi_signal_dbm + ' dBm');
        if (sys.ip_address) sysParts.push(sys.ip_address);
        if (sys.cpu_temp_c !== null && sys.cpu_temp_c !== undefined) sysParts.push(sys.cpu_temp_c + '°C');
        if (sys.uptime_human) sysParts.push('运行 ' + sys.uptime_human);
        document.getElementById('sysHealth').textContent = sysParts.join(' · ') || '--';

        const alerts = [];
        if (sys.under_voltage_now) alerts.push('检测到树莓派当前供电欠压！建议换用 5V/2A 独立充电头和短粗线，避免 WiFi 掉线或反复重启。');
        else if (sys.under_voltage_occurred) alerts.push('本次开机后曾发生过供电欠压，建议检查供电线与充电头。');
        if (st.last_error) alerts.push('最近提示：' + st.last_error);
        const alertEl = document.getElementById('healthAlert');
        if (alerts.length > 0) {
          alertEl.textContent = alerts.join(' ｜ ');
          alertEl.style.display = 'block';
        } else {
          alertEl.style.display = 'none';
        }

        const rtc = data.rtc || {};
        if (rtc.available) {
          const extra = rtc.temperature_c !== undefined ? (' · ' + rtc.temperature_c + '°C') : '';
          document.getElementById('rtcDetail').textContent = rtc.rtc_time + ' (' + rtc.mode + ')' + extra;
        } else {
          document.getElementById('rtcDetail').textContent = '不可用（' + (rtc.error || '未启用') + '）';
        }

        document.getElementById('cfgServerUrl').value = data.server_url || '';
        document.getElementById('cfgKey').value = data.download_key || '';
        document.getElementById('cfgSelection').value = data.selection_mode || 'random';
        document.getElementById('cfgScheduledMode').value = data.scheduled_mode || 'daily';
        document.getElementById('chkLowBattSkip').checked = data.low_battery_skip_refresh !== false;
      } catch (e) {
        showToast('读取状态失败：' + e, 4000);
      }
    }

    async function loadServerStats() {
      const chip = document.getElementById('serverChip');
      const topPill = document.getElementById('topServerPill');
      const renderEl = document.getElementById('serverRender');
      try {
        const res = await fetch('/api/server-stats');
        const d = await res.json();
        if (!res.ok || !d.reachable) throw new Error(d.error || '离线');
        const cnt = d.db_analyzed_count ?? 0;
        chip.textContent = '服务端在线 · ' + cnt + ' 张';
        chip.className = 'chip ok';
        topPill.innerHTML = '<span class="dot"></span> 服务端在线';
        topPill.className = 'pill ok';
        document.getElementById('kpiPhotos').textContent = cnt + ' 张';
        document.getElementById('kpiDailyCount').textContent = d.daily_count ? ('共 ' + d.daily_count + ' 张') : '尚未生成';
        document.getElementById('kpiDailyTime').textContent = d.daily_generated_at || '--';
        document.getElementById('kpiServerState').textContent = '在线正常';
        document.getElementById('kpiProxyState').textContent = d.proxy_configured ? 'Unraid 代理已就绪' : '直连模式';

        const parts = [];
        if (d.daily_generated_at) parts.push(d.daily_generated_at);
        if (d.daily_count) parts.push('共 ' + d.daily_count + ' 张');
        if (d.daily_fallback_diverse) parts.push('跨相册高分混选');
        else if (d.daily_used_md) parts.push('日期 ' + d.daily_used_md);
        renderEl.textContent = parts.join(' · ') || '尚未生成今日产物';
      } catch (e) {
        chip.textContent = '服务端离线';
        chip.className = 'chip warn';
        topPill.innerHTML = '<span class="dot"></span> 服务端离线';
        topPill.className = 'pill warn';
        document.getElementById('kpiServerState').textContent = '离线';
        document.getElementById('kpiProxyState').textContent = '本地缓存兜底可用';
        renderEl.textContent = '无法连接 Unraid（离线兜底缓存可用）';
      }
    }

    function toggleKeyVisibility() {
      const inp = document.getElementById('cfgKey');
      const btn = document.getElementById('btnToggleKey');
      const show = inp.type === 'password';
      inp.type = show ? 'text' : 'password';
      btn.textContent = show ? '隐藏' : '显示';
    }

    async function uploadLogs() {
      const btn = document.getElementById('btnUploadLogs');
      btn.disabled = true;
      showToast('正在打包并上报运行日志到 Unraid...', 4000);
      try {
        const res = await fetch('/api/upload-logs', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'});
        const data = await res.json();
        if (!res.ok || !data.ok) throw new Error(data.error || ('HTTP ' + res.status));
        showToast('上报成功（服务日志 ' + (data.journal_lines || 0) + ' 行）', 3500);
      } catch (e) {
        showToast('上报失败：' + e.message, 4500);
      } finally {
        btn.disabled = false;
      }
    }

    function openDeviceCenter() {
      const base = (document.getElementById('cfgServerUrl').value || '').trim().replace(/\\/+$/, '');
      if (!base) { showToast('请先配置 InkTime 服务端地址', 3000); return; }
      window.open(base + '/device', '_blank');
    }

    function openReviewPage() {
      const base = (document.getElementById('cfgServerUrl').value || '').trim().replace(/\\/+$/, '');
      if (!base) { showToast('请先配置 InkTime 服务端地址', 3000); return; }
      window.open(base + '/review', '_blank');
    }

    async function runAction(url, body=null) {
      setButtonsDisabled(true);
      showToast('正在执行，请稍候（刷屏约需 12 秒）...', 18000);
      try {
        const res = await fetch(url, {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: body ? JSON.stringify(body) : '{}'
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
        if (data.skipped_low_battery) showToast('电量过低已自动跳过刷屏保护电池', 4000);
        else if (data.skipped_unchanged) showToast('画面未变化，跳过刷屏保护屏幕寿命', 3200);
        else showToast('操作完成');
        await loadStatus();
        loadServerStats();
      } catch (e) {
        showToast('操作失败：' + e.message, 4500);
      } finally {
        setButtonsDisabled(false);
      }
    }

    async function runPaintingRandom() {
      const payload = {
        genre: (document.getElementById('creativePaintingGenre') || {}).value || 'all',
        framing_mode: (document.getElementById('creativeFramingMode') || {}).value || 'portrait_contain',
        painting_enhance: (document.getElementById('creativePaintingEnhance') || {}).value || 'medium',
      };
      setButtonsDisabled(true);
      showToast('正在挑选并装裱世界油画真迹，即将刷屏（约 15 秒）...', 25000);
      try {
        const res = await fetch('/api/paintings/random', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
        const pm = data.photo || {};
        showToast('已上屏：' + (pm.title_zh || '世界油画') + (pm.artist_zh ? (' · ' + pm.artist_zh) : ''), 4000);
        await loadStatus();
        loadPaintingsStatus();
      } catch (e) {
        showToast('换油画失败：' + e.message, 5000);
      } finally {
        setButtonsDisabled(false);
      }
    }

    async function saveConfig() {
      await runAction('/api/config', {
        server_url: document.getElementById('cfgServerUrl').value.trim(),
        download_key: document.getElementById('cfgKey').value.trim(),
        selection_mode: document.getElementById('cfgSelection').value,
        scheduled_mode: document.getElementById('cfgScheduledMode').value,
        low_battery_skip_refresh: document.getElementById('chkLowBattSkip').checked
      });
    }

    // ========== Analyze Task ==========
    let __analyzePollTimer = null;
    let __prevAnalyzeStatus = null;

    function renderAnalyzeStatus(d) {
      const st = d.status || 'idle';
      const isRunning = (st === 'running' || st === 'rendering');
      const chip = document.getElementById('analyzeChip');
      const chipMap = {
        idle: ['空闲 · 已入库 ' + (d.db_analyzed_count ?? '--') + ' 张', ''],
        running: ['分析中 ' + Number(d.percent || 0).toFixed(1) + '%', 'running'],
        rendering: ['正在重新渲染...', 'running'],
        completed: ['已完成 · 共 ' + (d.db_analyzed_count ?? '--') + ' 张', 'ok'],
        canceled: ['已手动停止', 'warn'],
        failed: ['执行失败', 'err'],
      };
      const [label, cls] = chipMap[st] || [st, ''];
      chip.textContent = label;
      chip.className = 'chip' + (cls ? (' ' + cls) : '');

      document.getElementById('analyzePhase').textContent = d.phase || '空闲';
      const progParts = [];
      if (d.batch_total > 0) progParts.push('本批 ' + (d.batch_done || 0) + '/' + d.batch_total);
      if (d.overall_total > 0) progParts.push('总计 ' + (d.overall_done || 0) + '/' + d.overall_total + ' (' + Number(d.percent || 0).toFixed(1) + '%)');
      else if (d.db_analyzed_count !== undefined) progParts.push('已入库 ' + d.db_analyzed_count + ' 张');
      if (isRunning && d.eta) progParts.push('预计剩余 ' + d.eta);
      if (d.elapsed_sec > 0 && !isRunning) progParts.push('耗时 ' + d.elapsed_sec + 's');
      if (d.batch_failed > 0) progParts.push('失败 ' + d.batch_failed + ' 张');
      document.getElementById('analyzeProgress').textContent = progParts.join(' · ') || '--';

      const fileParts = [];
      if (d.current_file) fileParts.push(d.current_file);
      if (d.last_caption) fileParts.push('「' + d.last_caption + '」');
      if (d.error) fileParts.push('错误：' + d.error);
      document.getElementById('analyzeFile').textContent = fileParts.join(' · ') || '--';

      const bar = document.getElementById('analyzeBar');
      const pct = Math.max(0, Math.min(100, Number(d.percent || 0)));
      bar.style.width = (st === 'idle' ? 0 : pct) + '%';
      bar.style.background = st === 'failed' ? 'var(--danger)' : (st === 'canceled' ? 'var(--warn)' : (isRunning ? 'var(--accent)' : 'var(--ok)'));

      document.getElementById('btnAnalyzeStart').disabled = isRunning;
      document.getElementById('btnAnalyzeCancel').disabled = !isRunning;

      const logsEl = document.getElementById('analyzeLogs');
      if (Array.isArray(d.logs) && d.logs.length > 0) {
        logsEl.textContent = d.logs.join('\\n');
        logsEl.scrollTop = logsEl.scrollHeight;
      }

      if (__prevAnalyzeStatus && (__prevAnalyzeStatus === 'running' || __prevAnalyzeStatus === 'rendering') && !isRunning) {
        if (st === 'completed') { showToast(d.phase || '照片分析完成！', 4000); loadStatus(); loadServerStats(); }
        else if (st === 'failed') showToast('分析失败：' + (d.error || d.phase), 5000);
        else if (st === 'canceled') showToast('分析任务已停止', 3000);
      }
      __prevAnalyzeStatus = st;

      if (isRunning) {
        if (!__analyzePollTimer) __analyzePollTimer = setInterval(pollAnalyzeStatus, 2000);
      } else if (__analyzePollTimer) {
        clearInterval(__analyzePollTimer);
        __analyzePollTimer = null;
      }
    }

    async function pollAnalyzeStatus() {
      try {
        const res = await fetch('/api/analyze/status');
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
        renderAnalyzeStatus(data);
      } catch (e) {
        document.getElementById('analyzeChip').textContent = '服务端未连接';
        document.getElementById('analyzeChip').className = 'chip warn';
        document.getElementById('analyzePhase').textContent = '无法连接 Unraid 服务端：' + e.message;
        if (__analyzePollTimer) { clearInterval(__analyzePollTimer); __analyzePollTimer = null; }
      }
    }

    async function startAnalyze() {
      const concurrency = Number(document.getElementById('selAnalyzeConc').value || 2);
      const autoRender = document.getElementById('chkAutoRender').checked;
      document.getElementById('btnAnalyzeStart').disabled = true;
      showToast('正在向 Unraid 下发照片分析任务...', 3000);
      try {
        const res = await fetch('/api/analyze/start', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({concurrency: concurrency, auto_render: autoRender})
        });
        const data = await res.json();
        if (res.status === 409) { showToast('已有分析任务正在运行，已同步进度', 3000); renderAnalyzeStatus(data); return; }
        if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
        showToast('分析任务已启动，正在实时刷新进度', 3000);
        renderAnalyzeStatus(data);
      } catch (e) {
        showToast('启动分析失败：' + e.message, 4500);
        document.getElementById('btnAnalyzeStart').disabled = false;
      }
    }

    async function cancelAnalyze() {
      if (!confirm('确认停止当前照片分析任务？（已分析入库的照片会保留）')) return;
      try {
        const res = await fetch('/api/analyze/cancel', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'});
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
        showToast('已发送停止指令', 2600);
        renderAnalyzeStatus(data);
      } catch (e) {
        showToast('停止失败：' + e.message, 4500);
      }
    }

    // ========== World Oil Painting Gallery & Creative Studio ==========
    let creativeCatalog = null;
    let creativePreviewTimer = null;
    let oilPreviewTimer = null;
    let selectedSamplePaintingId = '';

    function fillSimpleOptions(selId, items, selectedVal) {
      const sel = document.getElementById(selId);
      if (!sel) return;
      sel.innerHTML = '';
      (items || []).forEach(it => {
        const opt = document.createElement('option');
        opt.value = it.id;
        opt.textContent = it.label;
        if (it.id === selectedVal) opt.selected = true;
        sel.appendChild(opt);
      });
    }

    function updateSourcePillsUI(sourceVal) {
      document.getElementById('srcPillPhotos').classList.toggle('active', sourceVal === 'photos');
      document.getElementById('srcPillPaintings').classList.toggle('active', sourceVal === 'paintings');
      document.getElementById('srcPillMixed').classList.toggle('active', sourceVal === 'mixed');
    }

    async function quickSwitchSource(sourceVal) {
      const sel = document.getElementById('creativeDisplaySource');
      if (sel) sel.value = sourceVal;
      updateSourcePillsUI(sourceVal);
      await saveCreative(true);
    }

    function onFramingChange(fromPane) {
      const selOil = document.getElementById('creativeFramingMode');
      const selArt = document.getElementById('creativeFramingModeArt');
      const val = fromPane === 'art' ? selArt.value : selOil.value;
      selOil.value = val;
      selArt.value = val;
      refreshFramingDesc();
      if (fromPane === 'oil') updateOilPreview();
      else updateCreativePreview();
    }

    function refreshFramingDesc() {
      const val = (document.getElementById('creativeFramingMode') || {}).value || 'portrait_contain';
      const modes = (creativeCatalog && creativeCatalog.framing_modes) || [];
      const found = modes.find(x => x.id === val);
      const box = document.getElementById('framingDescBox');
      if (box) box.textContent = found ? found.desc : '';
    }

    function collectCreativePayload() {
      return {
        display_source: (document.getElementById('creativeDisplaySource') || {}).value || 'photos',
        framing_mode: (document.getElementById('creativeFramingMode') || {}).value || 'portrait_contain',
        painting_genre: (document.getElementById('creativePaintingGenre') || {}).value || 'all',
        painting_enhance: (document.getElementById('creativePaintingEnhance') || {}).value || 'medium',
        art_style: (document.getElementById('creativeStyle') || {}).value || 'none',
        art_engine: (document.getElementById('creativeEngine') || {}).value || 'local',
        art_intensity: (document.getElementById('creativeIntensity') || {}).value || 'medium',
        art_ukiyoe_seal: !!document.getElementById('chkUkiyoeSeal').checked,
        art_ai_daily_limit: Number(document.getElementById('creativeAiLimit').value || 2),
        weather_enabled: !!document.getElementById('chkWeatherEnabled').checked,
        weather_city: (document.getElementById('creativeWeatherCity').value || '').trim() || '上海',
        weather_ai_rerank: document.getElementById('creativeWeatherMode').value === 'ai',
        weather_show_badge: !!document.getElementById('chkWeatherBadge').checked,
      };
    }

    let __oilGalleryFilter = 'all';

    function renderPaintingsStatus(ps) {
      if (!ps) return;
      const cached = Number(ps.cached_total || 0);
      const total = Number(ps.catalog_total || 21);
      const liked = Number(ps.liked_total || 0);
      const disliked = Number(ps.disliked_total || 0);
      const lastSync = ps.last_auto_sync_date ? (' · 最近同步 ' + ps.last_auto_sync_date) : '';
      const pct = total > 0 ? Math.min(100, Math.round((cached / total) * 100)) : 0;

      document.getElementById('oilCacheChip').textContent = '已缓存 ' + cached + ' / ' + total + ' 幅';
      document.getElementById('libOilChip').textContent = cached + ' / ' + total + ' 幅已就绪';
      document.getElementById('libOilProgress').textContent =
        '已缓存 ' + cached + ' 幅 · 喜欢 ' + liked + ' 幅 · 已删 ' + disliked + ' 幅' + lastSync;
      document.getElementById('libOilBar').style.width = pct + '%';
      document.getElementById('kpiPaintings').textContent = cached + ' / ' + total;
      const prefEl = document.getElementById('oilPrefSummary');
      if (prefEl) prefEl.textContent = '已喜欢 ' + liked + ' · 已删 ' + disliked;

      const wrap = document.getElementById('oilSampleTags');
      wrap.innerHTML = '';
      (ps.sample_cached || []).forEach(it => {
        const tag = document.createElement('span');
        tag.className = 'sample-tag';
        tag.textContent = (it.liked ? '❤️ ' : '') + (it.title_zh || it.id) + (it.artist_zh ? (' · ' + it.artist_zh) : '');
        tag.onclick = () => {
          selectedSamplePaintingId = it.id;
          updateOilPreview();
        };
        wrap.appendChild(tag);
      });
    }

    async function loadPaintingsStatus() {
      try {
        const res = await fetch('/api/paintings/status');
        const d = await res.json();
        if (res.ok && d.ok) renderPaintingsStatus(d);
      } catch (e) {}
    }

    async function loadOilGallery(filterMode) {
      if (filterMode) __oilGalleryFilter = filterMode;
      const fAll = document.getElementById('oilFilterAll');
      const fLiked = document.getElementById('oilFilterLiked');
      if (fAll) fAll.classList.toggle('active', __oilGalleryFilter === 'all');
      if (fLiked) fLiked.classList.toggle('active', __oilGalleryFilter === 'liked');
      const grid = document.getElementById('oilGalleryGrid');
      if (!grid) return;

      try {
        const res = await fetch('/api/paintings/list?filter=' + encodeURIComponent(__oilGalleryFilter) + '&cached_only=1');
        const d = await res.json();
        if (!res.ok || !d.ok) throw new Error(d.error || ('HTTP ' + res.status));
        renderPaintingsStatus(d);
        if (fAll) fAll.textContent = '全部已缓存 (' + (d.cached_total || 0) + ')';
        if (fLiked) fLiked.textContent = '❤️ 我喜欢的 (' + (d.liked_total || 0) + ')';

        const items = d.items || [];
        grid.innerHTML = '';
        if (!items.length) {
          const empty = document.createElement('div');
          empty.className = 'hint-box';
          empty.style.gridColumn = '1 / -1';
          empty.textContent = __oilGalleryFilter === 'liked'
            ? '还没有标记喜欢的油画，去「全部已缓存」里点 ❤️ 收藏，或输入油画名搜索拉取吧。'
            : '本地尚未缓存油画，点击上方「缓存名画库」或输入油画名（如：星月夜）即可拉取真迹。';
          grid.appendChild(empty);
          return;
        }

        items.forEach(it => {
          const card = document.createElement('div');
          card.className = 'oil-card' + (it.liked ? ' is-liked' : '');

          const thumbBox = document.createElement('div');
          thumbBox.className = 'oil-thumb-box';
          thumbBox.title = '点击在上方预览装裱效果';
          thumbBox.onclick = () => {
            selectedSamplePaintingId = it.id;
            updateOilPreview();
            window.scrollTo({top: 0, behavior: 'smooth'});
          };
          const img = document.createElement('img');
          img.loading = 'lazy';
          img.alt = it.title_zh || it.id;
          img.src = '/api/paintings/thumb/' + encodeURIComponent(it.id) + '.jpg';
          thumbBox.appendChild(img);
          if (it.liked) {
            const b = document.createElement('span');
            b.className = 'oil-thumb-badge';
            b.textContent = '❤️ 喜欢';
            thumbBox.appendChild(b);
          }

          const body = document.createElement('div');
          body.className = 'oil-card-body';

          const titleEl = document.createElement('div');
          titleEl.className = 'oil-card-title';
          titleEl.textContent = it.title_zh || it.id;

          const metaEl = document.createElement('div');
          metaEl.className = 'oil-card-meta';
          metaEl.textContent = [it.artist_zh, it.year, it.museum_zh].filter(Boolean).join(' · ');

          const descEl = document.createElement('div');
          descEl.className = 'oil-card-desc';
          descEl.textContent = it.description_zh || '';

          const actions = document.createElement('div');
          actions.className = 'oil-card-actions';

          const btnLike = document.createElement('button');
          btnLike.type = 'button';
          btnLike.className = 'btn' + (it.liked ? ' liked' : '');
          btnLike.textContent = it.liked ? '❤️ 已喜欢' : '🤍 喜欢';
          btnLike.onclick = () => togglePaintingLike(it.id, !it.liked);

          const btnShow = document.createElement('button');
          btnShow.type = 'button';
          btnShow.className = 'btn gold';
          btnShow.textContent = '🖼️ 上屏';
          btnShow.onclick = () => displayPainting(it.id, it.title_zh || it.id);

          const btnDel = document.createElement('button');
          btnDel.type = 'button';
          btnDel.className = 'btn danger';
          btnDel.textContent = '🗑️ 删';
          btnDel.title = '不喜欢并永久删除，后续不再拉取';
          btnDel.onclick = () => dislikePainting(it.id, it.title_zh || it.id);

          actions.appendChild(btnLike);
          actions.appendChild(btnShow);
          actions.appendChild(btnDel);

          body.appendChild(titleEl);
          body.appendChild(metaEl);
          body.appendChild(descEl);
          body.appendChild(actions);

          card.appendChild(thumbBox);
          card.appendChild(body);
          grid.appendChild(card);
        });
      } catch (e) {
        grid.innerHTML = '<div class="hint-box" style="grid-column:1 / -1;">画廊加载失败：' + e.message + '</div>';
      }
    }

    async function togglePaintingLike(paintingId, liked) {
      try {
        const res = await fetch('/api/paintings/like', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({painting_id: paintingId, liked: !!liked}),
        });
        const d = await res.json();
        if (!res.ok || !d.ok) throw new Error(d.error || ('HTTP ' + res.status));
        if (__currentPaintingId === d.painting_id) {
          __currentPaintingLiked = !!d.liked;
          _renderHomeOilFeedback();
        }
        showToast(d.liked ? '❤️ 已加入喜欢列表（轮播将优先展示）' : '已取消喜欢', 2600);
        loadOilGallery();
      } catch (e) {
        showToast('操作失败：' + e.message, 4000);
      }
    }

    async function dislikePainting(paintingId, title) {
      if (!confirm('确认不喜欢「' + (title || paintingId) + '」？\\n将立即删除本地图片并永久屏蔽，后续不再拉取。')) return false;
      try {
        const res = await fetch('/api/paintings/dislike', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({painting_id: paintingId}),
        });
        const d = await res.json();
        if (!res.ok || !d.ok) throw new Error(d.error || ('HTTP ' + res.status));
        showToast('已删除并永久屏蔽该油画', 3000);
        if (selectedSamplePaintingId === paintingId) selectedSamplePaintingId = '';
        await loadOilGallery();
        updateOilPreview();
        return true;
      } catch (e) {
        showToast('删除失败：' + e.message, 4200);
        return false;
      }
    }

    async function toggleHomePaintingLike() {
      if (!__currentPaintingId) return;
      await togglePaintingLike(__currentPaintingId, !__currentPaintingLiked);
    }

    async function dislikeHomePaintingAndNext() {
      if (!__currentPaintingId) return;
      const ok = await dislikePainting(__currentPaintingId, __currentPaintingTitle);
      if (ok) {
        await runPaintingRandom();
      }
    }

    async function displayPainting(paintingId, title) {
      const payload = {
        painting_id: paintingId,
        framing_mode: (document.getElementById('creativeFramingMode') || {}).value || 'portrait_contain',
        painting_enhance: (document.getElementById('creativePaintingEnhance') || {}).value || 'medium',
      };
      setButtonsDisabled(true);
      showToast('正在将「' + (title || paintingId) + '」装裱并刷上相框（约 12 秒）...', 22000);
      try {
        const res = await fetch('/api/paintings/display', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify(payload),
        });
        const d = await res.json();
        if (!res.ok) throw new Error(d.error || ('HTTP ' + res.status));
        showToast('已上屏：' + (title || paintingId), 3500);
        await loadStatus();
      } catch (e) {
        showToast('上屏失败：' + e.message, 4800);
      } finally {
        setButtonsDisabled(false);
      }
    }

    async function searchPaintings(quickQuery) {
      const inp = document.getElementById('oilSearchInput');
      if (typeof quickQuery === 'string' && quickQuery) inp.value = quickQuery;
      const q = (inp.value || '').trim();
      if (!q) { showToast('请输入油画名称或画家名', 2600); inp.focus(); return; }
      const btn = document.getElementById('btnOilSearch');
      btn.disabled = true;
      showToast('正在克利夫兰 / 大都会 / 维基共享馆藏检索「' + q + '」...', 40000);
      try {
        const res = await fetch('/api/paintings/search', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({query: q, limit: 3}),
        });
        const d = await res.json();
        if (!res.ok || !d.ok) throw new Error(d.error || ('HTTP ' + res.status));
        const fetchedN = Number(d.fetched_count || 0);
        const localN = Number(d.matched_local_count || 0);
        if (fetchedN > 0) {
          const names = (d.fetched || []).map(x => x.title_zh).filter(Boolean).join('、');
          showToast('新拉取 ' + fetchedN + ' 幅：' + names, 5500);
        } else if (localN > 0) {
          showToast('本地已有 ' + localN + ' 幅相关油画，已在下方画廊展示', 4000);
        } else {
          const errHint = (d.errors && d.errors.length) ? ('；原因：' + d.errors[0]) : '';
          showToast('未检索到新画作「' + q + '」（关键词：' + (d.search_query_en || q) + errHint + '）', 6000);
        }
        await loadOilGallery('all');
        if (d.fetched && d.fetched[0]) {
          selectedSamplePaintingId = d.fetched[0].id;
          updateOilPreview();
        }
      } catch (e) {
        showToast('检索拉取失败：' + e.message, 5000);
      } finally {
        btn.disabled = false;
      }
    }

    async function syncPaintings(limit=8, discoverNew=false) {
      const btns = document.querySelectorAll('#btnOilSyncQuick,#btnSyncCurated,#btnDiscoverPaintings,#btnOilDiscoverInline');
      btns.forEach(b => b.disabled = true);
      showToast(discoverNew ? '正在从克利夫兰 / 大都会 / 维基共享发现并拉取全新油画...' : '正在批量拉取高清世界油画到本地缓存（约 10~30 秒）...', 35000);
      try {
        const genre = (document.getElementById('creativePaintingGenre') || {}).value || 'all';
        const res = await fetch('/api/paintings/sync', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({limit: limit, genre: genre, discover_new: !!discoverNew, force_discover: !!discoverNew}),
        });
        const d = await res.json();
        if (!res.ok || !d.ok) throw new Error(d.error || ('HTTP ' + res.status));
        const dlN = Number(d.downloaded || 0);
        let msg = '同步完成：新缓存 ' + dlN + ' 幅，本地共 ' + (d.cached_total || 0) + ' 幅可用';
        if (dlN === 0) {
          const firstErr = (d.errors && d.errors[0]) || (d.failed && d.failed[0] && d.failed[0].error) || '';
          if (firstErr) msg += '（原因：' + firstErr + '）';
        }
        showToast(msg, dlN === 0 ? 6500 : 4500);
        await loadPaintingsStatus();
        await loadOilGallery();
        updateOilPreview();
      } catch (e) {
        showToast('拉取油画失败：' + e.message, 5000);
      } finally {
        btns.forEach(b => b.disabled = false);
      }
    }

    function onOilPreviewChange() {
      selectedSamplePaintingId = '';
      updateOilPreview();
    }

    function updateOilPreview() {
      clearTimeout(oilPreviewTimer);
      oilPreviewTimer = setTimeout(() => {
        const p = collectCreativePayload();
        const qs = new URLSearchParams({
          framing_mode: p.framing_mode,
          painting_enhance: p.painting_enhance,
          painting_genre: p.painting_genre,
          orientation: __currentOrientation || 'landscape',
          t: String(Date.now()),
        });
        if (selectedSamplePaintingId) qs.set('painting_id', selectedSamplePaintingId);
        const img = document.getElementById('oilPreviewImg');
        const hint = document.getElementById('oilPreviewHint');
        if (hint) hint.textContent = '正在生成世界油画 E6 装裱预览...';
        img.onload = () => {
          img.style.display = 'block';
          if (hint) hint.textContent = '预览已更新（6 色墨水屏真实效果 · 底部含画名/画家/年代/简短导览）';
        };
        img.onerror = () => {
          if (hint) hint.textContent = '预览加载失败（请确认 Unraid 服务端已升级并在线）';
        };
        img.src = '/api/paintings/preview.png?' + qs.toString();
      }, 160);
    }

    function refreshCreativeFormVisibility() {
      const p = collectCreativePayload();
      const isArt = p.art_style !== 'none';
      document.getElementById('creativeIntensityRow').style.display = isArt ? '' : 'none';
      document.getElementById('creativeEngineRow').style.display = isArt ? '' : 'none';
      document.getElementById('creativeSealRow').style.display = (p.art_style === 'ukiyoe') ? '' : 'none';
      document.getElementById('creativeAiLimitRow').style.display = (isArt && p.art_engine === 'ai') ? '' : 'none';
      document.getElementById('weatherConfigBox').style.display = p.weather_enabled ? '' : 'none';

      const descParts = [];
      if (creativeCatalog) {
        const stObj = (creativeCatalog.art_styles || []).find(x => x.id === p.art_style);
        const engObj = (creativeCatalog.art_engines || []).find(x => x.id === p.art_engine);
        if (stObj) {
          descParts.push(stObj.desc);
          document.getElementById('artStyleChip').textContent = stObj.label.replace(/（.*）/, '');
        }
        if (isArt && engObj) descParts.push(engObj.desc);
      }
      document.getElementById('creativeArtDesc').textContent = descParts.join(' ｜ ');
      updateSourcePillsUI(p.display_source);
      refreshFramingDesc();
    }

    function updateCreativePreview() {
      clearTimeout(creativePreviewTimer);
      creativePreviewTimer = setTimeout(() => {
        const p = collectCreativePayload();
        const qs = new URLSearchParams({
          framing_mode: p.framing_mode,
          art_style: p.art_style,
          art_engine: p.art_engine,
          art_intensity: p.art_intensity,
          art_ukiyoe_seal: p.art_ukiyoe_seal ? '1' : '0',
          weather_enabled: p.weather_enabled ? '1' : '0',
          weather_show_badge: p.weather_show_badge ? '1' : '0',
          weather_city: p.weather_city,
          orientation: __currentOrientation || 'landscape',
          t: String(Date.now()),
        });
        const img = document.getElementById('creativePreviewImg');
        const hint = document.getElementById('creativePreviewHint');
        hint.textContent = '正在生成 6 色墨水屏效果预览...';
        img.onload = () => {
          img.style.display = 'block';
          hint.textContent = p.art_engine === 'ai' && p.art_style !== 'none'
            ? '实时预览采用本地引擎零费用示意；点击「保存并刷上相框」后将调用 AI 并缓存。'
            : '预览已更新（1:1 真实 Spectra 6 六色渲染效果）';
        };
        img.onerror = () => { hint.textContent = '预览加载失败（请确认 Unraid 服务端已在线）'; };
        img.src = '/api/creative/preview.png?' + qs.toString();
      }, 180);
    }

    function onCreativeChange(refreshPreview) {
      refreshCreativeFormVisibility();
      if (refreshPreview) updateCreativePreview();
    }

    async function loadCreative() {
      const chip = document.getElementById('creativeChip');
      try {
        const res = await fetch('/api/creative');
        const d = await res.json();
        if (!res.ok || !d.ok) throw new Error(d.error || ('HTTP ' + res.status));
        creativeCatalog = d;
        const s = d.settings || {};

        fillSimpleOptions('creativeDisplaySource', d.display_sources, s.display_source || 'photos');
        fillSimpleOptions('creativeFramingMode', d.framing_modes, s.framing_mode || 'portrait_contain');
        fillSimpleOptions('creativeFramingModeArt', d.framing_modes, s.framing_mode || 'portrait_contain');
        fillSimpleOptions('creativePaintingGenre', d.painting_genres, s.painting_genre || 'all');
        document.getElementById('creativePaintingEnhance').value = s.painting_enhance || 'medium';

        fillSimpleOptions('creativeStyle', d.art_styles, s.art_style || 'none');
        fillSimpleOptions('creativeEngine', d.art_engines, s.art_engine || 'local');
        fillSimpleOptions('creativeIntensity', d.art_intensities, s.art_intensity || 'medium');
        fillSimpleOptions('creativeWeatherMode', d.weather_modes, s.weather_ai_rerank ? 'ai' : 'local');
        document.getElementById('chkUkiyoeSeal').checked = s.art_ukiyoe_seal !== false;
        document.getElementById('creativeAiLimit').value = String(s.art_ai_daily_limit || 2);
        document.getElementById('chkWeatherEnabled').checked = !!s.weather_enabled;
        document.getElementById('creativeWeatherCity').value = s.weather_city || '上海';
        document.getElementById('chkWeatherBadge').checked = s.weather_show_badge !== false;

        const srcObj = (d.display_sources || []).find(x => x.id === (s.display_source || 'photos'));
        const parts = [];
        if (srcObj) parts.push(srcObj.label.replace(/（.*）/, ''));
        if (s.weather_enabled) parts.push('懂天气');
        chip.textContent = parts.join(' · ') || '默认';
        chip.className = 'chip ' + (s.display_source === 'paintings' ? 'gold' : 'ok');

        const wBadge = document.getElementById('weatherLiveBadge');
        if (d.weather && d.weather.badge) {
          wBadge.textContent = d.weather.badge;
          wBadge.className = 'chip ok';
        } else {
          wBadge.textContent = s.weather_enabled ? '等待同步天气' : '未启用';
          wBadge.className = 'chip';
        }
        const latest = d.latest_creative || {};
        if (latest.weather_summary) {
          document.getElementById('weatherSummaryDesc').textContent = '最近选片导语：' + latest.weather_summary;
        }
        if (d.paintings_status) renderPaintingsStatus(d.paintings_status);

        refreshCreativeFormVisibility();
        if (__activeTab === 'studio') {
          if (__activeSubTab === 'oil') updateOilPreview();
          else if (__activeSubTab === 'art') updateCreativePreview();
        }
      } catch (e) {
        chip.textContent = '服务端离线';
        chip.className = 'chip warn';
      }
    }

    async function probeWeather() {
      const city = (document.getElementById('creativeWeatherCity').value || '').trim() || '上海';
      const btn = document.getElementById('btnTestWeather');
      btn.disabled = true;
      showToast('正在查询「' + city + '」实时天气...', 4000);
      try {
        const res = await fetch('/api/creative/weather?city=' + encodeURIComponent(city) + '&force=1');
        const d = await res.json();
        if (!res.ok || !d.ok) throw new Error(d.error || ('HTTP ' + res.status));
        const w = d.weather || {};
        document.getElementById('weatherLiveBadge').textContent = w.badge || '';
        document.getElementById('weatherLiveBadge').className = 'chip ok';
        document.getElementById('weatherSummaryDesc').textContent =
          '实况：' + (w.city || city) + ' · ' + (w.condition_zh || '') + ' · 当前 ' + w.temp_c + '°C（' + w.temp_min_c + '~' + w.temp_max_c + '°C）';
        showToast('天气获取成功：' + (w.badge || city), 3500);
      } catch (e) {
        showToast('天气查询失败：' + e.message, 4500);
      } finally {
        btn.disabled = false;
      }
    }

    async function saveCreative(refreshScreen) {
      const btns = document.querySelectorAll('#btnOilApply,#btnOilSaveOnly,#btnCreativeApply,#btnCreativeSaveOnly,#btnCreativeReset,#btnWeatherApply,#btnWeatherSaveOnly');
      btns.forEach(b => b.disabled = true);
      showToast(refreshScreen ? '正在保存、按新配置渲染并刷上相框（约 15~25 秒）...' : '正在保存并重新渲染今日画面...', 30000);
      try {
        const payload = Object.assign({}, collectCreativePayload(), {
          rerender: true,
          refresh_screen: !!refreshScreen,
        });
        const res = await fetch('/api/creative', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok || !data.ok) throw new Error(data.error || ('HTTP ' + res.status));
        if (data.rerender_error) {
          showToast('配置已保存，但渲染提示：' + data.rerender_error, 5000);
        } else if (refreshScreen && data.screen_refreshed) {
          showToast('配置已生效并刷上墨水屏！', 3800);
        } else if (data.rerendered) {
          showToast('配置已保存并完成重渲', 3500);
        } else {
          showToast('配置已保存', 3000);
        }
        await loadCreative();
        if (refreshScreen) {
          await loadStatus();
          loadServerStats();
        }
      } catch (e) {
        showToast('保存失败：' + e.message, 4800);
      } finally {
        btns.forEach(b => b.disabled = false);
      }
    }

    async function resetCreative() {
      if (!confirm('确认恢复为默认「个人相册 + 原图 + 智能装裱」？')) return;
      showToast('正在恢复默认并重新渲染...', 15000);
      try {
        const res = await fetch('/api/creative', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({reset: true, rerender: true, refresh_screen: false}),
        });
        const data = await res.json();
        if (!res.ok || !data.ok) throw new Error(data.error || ('HTTP ' + res.status));
        showToast('已恢复默认设置', 3000);
        await loadCreative();
      } catch (e) {
        showToast('恢复失败：' + e.message, 4500);
      }
    }

    // ========== Typography ==========
    let __typoPresets = [];

    function _fillSelect(elId, options, selectedVal) {
      const el = document.getElementById(elId);
      el.innerHTML = '';
      for (const opt of options) {
        const o = document.createElement('option');
        o.value = opt.value;
        o.textContent = opt.label;
        if (opt.value === selectedVal) o.selected = true;
        el.appendChild(o);
      }
    }

    function _collectTypoPayload() {
      return {
        style_preset: document.getElementById('typoStyle').value || 'legacy',
        weight_level: document.getElementById('typoWeight').value || 'standard',
        size_preset: document.getElementById('typoSize').value || 'standard',
        caption_font: document.getElementById('typoCaptionFont').value || 'auto',
        meta_font: document.getElementById('typoMetaFont').value || 'same',
        date_color: document.getElementById('typoDateColor').value || 'black',
      };
    }

    function onTypoStyleChange(skipPreview=false) {
      const styleId = document.getElementById('typoStyle').value;
      const preset = __typoPresets.find(p => p.id === styleId);
      const descEl = document.getElementById('typoStyleDesc');
      const weightRow = document.getElementById('typoWeightRow');
      const weightSel = document.getElementById('typoWeight');
      if (preset) {
        descEl.textContent = preset.desc || '';
        const enabled = !!preset.supports_weight;
        weightSel.disabled = !enabled;
        weightRow.style.opacity = enabled ? '1' : '0.45';
      } else {
        descEl.textContent = '';
      }
      if (!skipPreview) updateTypoPreview();
    }

    function updateTypoPreview() {
      const p = _collectTypoPayload();
      const zoom2 = document.getElementById('chkTypoZoom2').checked;
      const wrap = document.getElementById('typoPreviewWrap');
      wrap.className = 'typo-preview-wrap' + (zoom2 ? ' zoom2' : '');
      const qs = new URLSearchParams({
        style_preset: p.style_preset,
        weight_level: p.weight_level,
        size_preset: p.size_preset,
        caption_font: p.caption_font,
        meta_font: p.meta_font,
        date_color: p.date_color,
        zoom: zoom2 ? '2' : '1',
        t: String(Date.now()),
      });
      const img = document.getElementById('typoPreviewImg');
      const hint = document.getElementById('typoPreviewHint');
      hint.textContent = '预览生成中...';
      img.onload = () => {
        img.style.display = 'block';
        hint.textContent = zoom2 ? '当前为 2 倍像素放大预览' : '1:1 真实墨水屏像素预览';
      };
      img.onerror = () => { hint.textContent = '预览加载失败（请确认 Unraid 已在线）'; };
      img.src = '/api/typography/preview.png?' + qs.toString();
    }

    async function loadTypography() {
      const chip = document.getElementById('typoChip');
      try {
        const res = await fetch('/api/typography');
        const d = await res.json();
        if (!res.ok || !d.ok) throw new Error(d.error || ('HTTP ' + res.status));
        __typoPresets = d.style_presets || [];
        const s = d.settings || {};

        _fillSelect('typoStyle', __typoPresets.map(x => ({value: x.id, label: x.label})), s.style_preset || 'legacy');
        _fillSelect('typoWeight', (d.weight_levels || []).map(x => ({value: x.id, label: x.label})), s.weight_level || 'bold');
        _fillSelect('typoSize', (d.size_presets || []).map(x => ({value: x.id, label: x.label})), s.size_preset || 'standard');
        _fillSelect('typoDateColor', (d.date_colors || []).map(x => ({value: x.id, label: x.label})), s.date_color || 'black');

        const defLabel = d.default_font_label ? ('跟随默认（' + d.default_font_label + '）') : '跟随系统默认';
        const fontOpts = [{value: 'auto', label: defLabel}].concat((d.fonts || []).map(f => ({value: f.key, label: f.label})));
        const metaOpts = [{value: 'same', label: '与正文一致'}].concat((d.fonts || []).map(f => ({value: f.key, label: f.label})));
        _fillSelect('typoCaptionFont', fontOpts, s.caption_font || 'auto');
        _fillSelect('typoMetaFont', metaOpts, s.meta_font || 'same');

        const activePreset = __typoPresets.find(x => x.id === (s.style_preset || 'legacy'));
        chip.textContent = activePreset ? activePreset.label.replace(/（.*）/, '') : '经典默认';
        chip.className = 'chip ' + (d.customized ? 'ok' : '');
        onTypoStyleChange(true);
      } catch (e) {
        chip.textContent = '服务端离线';
        chip.className = 'chip warn';
      }
    }

    async function saveTypography(refreshScreen) {
      const btns = document.querySelectorAll('#btnTypoApply,#btnTypoSaveOnly,#btnTypoReset');
      btns.forEach(b => b.disabled = true);
      showToast(refreshScreen ? '正在保存、重新渲染并刷上墨水屏（约 15 秒）...' : '正在保存并重新渲染今日图片...', 20000);
      try {
        const payload = Object.assign({}, _collectTypoPayload(), { rerender: true, refresh_screen: !!refreshScreen });
        const res = await fetch('/api/typography', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok || !data.ok) throw new Error(data.error || ('HTTP ' + res.status));
        if (refreshScreen && data.screen_refreshed) showToast('文字样式已保存并刷上相框！', 3500);
        else if (data.rerendered) showToast('文字样式已保存，今日画面已按新样式重渲', 3500);
        else showToast('文字样式已保存', 3000);
        await loadTypography();
        if (refreshScreen) { await loadStatus(); loadServerStats(); }
      } catch (e) {
        showToast('保存文字样式失败：' + e.message, 4500);
      } finally {
        btns.forEach(b => b.disabled = false);
      }
    }

    async function resetTypography() {
      if (!confirm('确认恢复为旧版默认文字样式？')) return;
      const btns = document.querySelectorAll('#btnTypoApply,#btnTypoSaveOnly,#btnTypoReset');
      btns.forEach(b => b.disabled = true);
      showToast('正在恢复默认样式并重新渲染...', 12000);
      try {
        const res = await fetch('/api/typography', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({reset: true, rerender: true, refresh_screen: false}),
        });
        const data = await res.json();
        if (!res.ok || !data.ok) throw new Error(data.error || ('HTTP ' + res.status));
        showToast('已恢复旧版默认样式', 3000);
        await loadTypography();
        updateTypoPreview();
      } catch (e) {
        showToast('恢复失败：' + e.message, 4500);
      } finally {
        btns.forEach(b => b.disabled = false);
      }
    }

    // ========== Boot ==========
    (function init() {
      try {
        const savedSub = localStorage.getItem('inktime_subtab');
        if (savedSub && ['oil', 'art', 'weather', 'typo'].includes(savedSub)) {
          __activeSubTab = savedSub;
          document.querySelectorAll('.seg-btn[data-sub]').forEach(b => b.classList.toggle('active', b.dataset.sub === savedSub));
          document.querySelectorAll('.sub-pane').forEach(p => p.classList.toggle('active', p.id === 'sub-' + savedSub));
        }
        const savedTab = localStorage.getItem('inktime_tab');
        if (savedTab && ['home', 'studio', 'library', 'device'].includes(savedTab)) {
          switchTab(savedTab);
        }
      } catch (e) {}
      loadStatus();
      loadServerStats();
      loadCreative();
      loadTypography();
      pollAnalyzeStatus();
    })();
  </script>
</body>
</html>
"""


def create_app(
    config_path: Path = DEFAULT_CONFIG_PATH,
    simulate_override: Optional[bool] = None,
) -> Flask:
    app = Flask(__name__)
    client = InkTimePhotoPainterClient(config_path=config_path, simulate_override=simulate_override)

    @app.get("/")
    def index() -> Response:
        return Response(PANEL_HTML, mimetype="text/html; charset=utf-8")

    @app.get("/api/status")
    def api_status():
        status = client.get_status()
        status["download_key"] = client.cfg.get("download_key", "")
        return jsonify(status)

    @app.get("/api/preview.png")
    def api_preview():
        status = client.get_status()
        state = status.get("state") or {}
        preview_str = state.get("last_preview_file") or ""
        if preview_str:
            p = Path(preview_str)
            if p.exists() and p.is_file():
                return send_file(p, mimetype="image/png", as_attachment=False)
        mock_png = client.cache_dir / "mock_epd" / "mock_epd_screen.png"
        if mock_png.exists() and mock_png.is_file():
            return send_file(mock_png, mimetype="image/png", as_attachment=False)
        abort(404)

    @app.post("/api/refresh")
    def api_refresh():
        body: Dict[str, Any] = request.get_json(silent=True) or {}
        idx = body.get("index")
        force = bool(body.get("force", True))
        try:
            res = client.refresh(index=int(idx) if idx is not None else None, force=force)
            return jsonify(res)
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500

    @app.post("/api/next")
    def api_next():
        try:
            return jsonify(client.next_photo())
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500

    @app.post("/api/random")
    def api_random():
        try:
            return jsonify(client.random_photo())
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500

    @app.post("/api/paintings/random")
    def api_paintings_random():
        body: Dict[str, Any] = request.get_json(silent=True) or {}
        try:
            return jsonify(
                client.random_painting(
                    genre=body.get("genre"),
                    framing_mode=body.get("framing_mode"),
                    painting_enhance=body.get("painting_enhance"),
                )
            )
        except Exception as exc:
            return jsonify({"error": str(exc)}), 502

    @app.get("/api/paintings/status")
    def api_paintings_status():
        try:
            return jsonify(client.get_server_paintings_status())
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 502

    @app.get("/api/paintings/list")
    def api_paintings_list():
        filter_mode = str(request.args.get("filter") or "all").strip().lower()
        cached_only = str(request.args.get("cached_only") or "1").strip().lower() not in ("0", "false", "no")
        try:
            return jsonify(client.list_server_paintings(filter_mode=filter_mode, cached_only=cached_only))
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 502

    @app.get("/api/paintings/thumb/<painting_id>.jpg")
    def api_paintings_thumb(painting_id: str):
        try:
            jpg_bytes = client.fetch_server_painting_thumb(painting_id)
            resp = Response(jpg_bytes, mimetype="image/jpeg")
            resp.headers["Cache-Control"] = "public, max-age=3600"
            return resp
        except Exception as exc:
            return jsonify({"error": str(exc)}), 404

    @app.post("/api/paintings/like")
    def api_paintings_like():
        body: Dict[str, Any] = request.get_json(silent=True) or {}
        pid = str(body.get("painting_id") or body.get("id") or "").strip()
        liked = bool(body.get("liked", True))
        try:
            return jsonify(client.like_server_painting(painting_id=pid, liked=liked))
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 502

    @app.post("/api/paintings/dislike")
    def api_paintings_dislike():
        body: Dict[str, Any] = request.get_json(silent=True) or {}
        pid = str(body.get("painting_id") or body.get("id") or "").strip()
        try:
            return jsonify(client.dislike_server_painting(painting_id=pid))
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 502

    @app.post("/api/paintings/search")
    def api_paintings_search():
        body: Dict[str, Any] = request.get_json(silent=True) or {}
        query = str(body.get("query") or "").strip()
        try:
            limit = int(body.get("limit", 3))
        except Exception:
            limit = 3
        try:
            return jsonify(client.search_server_paintings(query=query, limit=limit))
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 502

    @app.post("/api/paintings/display")
    def api_paintings_display():
        body: Dict[str, Any] = request.get_json(silent=True) or {}
        pid = str(body.get("painting_id") or body.get("id") or "").strip()
        try:
            return jsonify(
                client.display_specific_painting(
                    painting_id=pid,
                    framing_mode=body.get("framing_mode"),
                    painting_enhance=body.get("painting_enhance"),
                )
            )
        except Exception as exc:
            return jsonify({"error": str(exc)}), 502

    @app.post("/api/paintings/sync")
    def api_paintings_sync():
        body: Dict[str, Any] = request.get_json(silent=True) or {}
        try:
            limit = int(body.get("limit", 8))
        except Exception:
            limit = 8
        genre = str(body.get("genre") or "all")
        discover_new = bool(body.get("discover_new", False))
        force_discover = body.get("force_discover")
        try:
            return jsonify(
                client.sync_server_paintings(
                    limit=limit,
                    genre=genre,
                    discover_new=discover_new,
                    force_discover=bool(force_discover) if force_discover is not None else discover_new,
                )
            )
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 502

    @app.get("/api/paintings/preview.png")
    def api_paintings_preview():
        params = {
            k: str(v)
            for k, v in request.args.items()
            if k in ("framing_mode", "painting_enhance", "painting_genre", "orientation", "painting_id")
        }
        try:
            png_bytes = client.fetch_server_painting_preview(params)
            resp = Response(png_bytes, mimetype="image/png")
            resp.headers["Cache-Control"] = "no-store"
            return resp
        except Exception as exc:
            return jsonify({"error": str(exc)}), 502

    @app.post("/api/analyze/start")
    def api_analyze_start():
        body: Dict[str, Any] = request.get_json(silent=True) or {}
        try:
            concurrency = int(body.get("concurrency", 2))
        except Exception:
            concurrency = 2
        auto_render = bool(body.get("auto_render", True))
        try:
            code, data = client.start_server_analyze(concurrency=concurrency, auto_render=auto_render)
            return jsonify(data), code
        except Exception as exc:
            return jsonify({"error": str(exc)}), 502

    @app.get("/api/analyze/status")
    def api_analyze_status():
        try:
            return jsonify(client.get_server_analyze_status())
        except Exception as exc:
            return jsonify({"error": str(exc)}), 502

    @app.post("/api/analyze/cancel")
    def api_analyze_cancel():
        try:
            return jsonify(client.cancel_server_analyze())
        except Exception as exc:
            return jsonify({"error": str(exc)}), 502

    @app.post("/api/toggle-orientation")
    def api_toggle_orientation():
        body: Dict[str, Any] = request.get_json(silent=True) or {}
        refresh_now = bool(body.get("refresh_now", True))
        try:
            return jsonify(client.toggle_orientation(refresh_now=refresh_now))
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500

    @app.post("/api/orientation")
    def api_set_orientation():
        body: Dict[str, Any] = request.get_json(silent=True) or {}
        orient = str(body.get("orientation", "")).strip().lower()
        if orient not in VALID_ORIENTATIONS:
            return jsonify({"error": f"orientation 必须为 {VALID_ORIENTATIONS}"}), 400
        refresh_now = bool(body.get("refresh_now", True))
        try:
            return jsonify(client.set_orientation(orient, refresh_now=refresh_now))
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500

    @app.post("/api/toggle-rotate180")
    def api_toggle_rotate180():
        body: Dict[str, Any] = request.get_json(silent=True) or {}
        refresh_now = bool(body.get("refresh_now", True))
        try:
            return jsonify(client.toggle_rotate_180(refresh_now=refresh_now))
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500

    @app.post("/api/clear")
    def api_clear():
        try:
            return jsonify(client.clear_screen())
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500

    @app.post("/api/rtc/sync")
    def api_rtc_sync():
        res = sync_system_to_rtc()
        if not res.get("ok"):
            return jsonify({"error": res.get("stderr") or "hwclock 同步失败", **res}), 500
        return jsonify(res)

    @app.get("/api/server-stats")
    def api_server_stats():
        return jsonify(client.get_server_stats())

    @app.post("/api/upload-logs")
    def api_upload_logs():
        res = client.upload_diagnostics(event="manual", include_logs=True)
        return jsonify(res), (200 if res.get("ok") else 502)

    @app.get("/api/typography")
    def api_typography_get():
        try:
            return jsonify(client.get_server_typography())
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 502

    @app.post("/api/typography")
    def api_typography_save():
        body: Dict[str, Any] = request.get_json(silent=True) or {}
        refresh_screen = bool(body.get("refresh_screen", False))
        try:
            server_res = client.save_server_typography(body)
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 502

        screen_refreshed = False
        refresh_error = ""
        if refresh_screen:
            try:
                status = client.get_status()
                st = status.get("state") or {}
                cur_idx = st.get("last_index")
                target_idx = int(cur_idx) if (st.get("last_mode") == "daily" and isinstance(cur_idx, int)) else 0
                client.refresh(index=target_idx, force=True)
                screen_refreshed = True
            except Exception as exc:
                refresh_error = str(exc)

        out = dict(server_res)
        out["screen_refreshed"] = screen_refreshed
        if refresh_error:
            out["refresh_error"] = refresh_error
        return jsonify(out)

    @app.get("/api/typography/preview.png")
    def api_typography_preview():
        params = {
            k: str(v)
            for k, v in request.args.items()
            if k in ("style_preset", "weight_level", "size_preset", "caption_font", "meta_font", "date_color", "zoom", "text")
        }
        try:
            png_bytes = client.fetch_server_typography_preview(params)
            resp = Response(png_bytes, mimetype="image/png")
            resp.headers["Cache-Control"] = "no-store"
            return resp
        except Exception as exc:
            return jsonify({"error": str(exc)}), 502

    @app.get("/api/creative")
    def api_creative_get():
        try:
            with_weather = str(request.args.get("with_weather", "")).strip() == "1"
            return jsonify(client.get_server_creative(with_weather=with_weather))
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 502

    @app.post("/api/creative")
    def api_creative_save():
        body: Dict[str, Any] = request.get_json(silent=True) or {}
        refresh_screen = bool(body.get("refresh_screen", False))
        try:
            server_res = client.save_server_creative(body)
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 502

        screen_refreshed = False
        refresh_error = ""
        if refresh_screen:
            try:
                client.refresh(index=0, force=True)
                screen_refreshed = True
            except Exception as exc:
                refresh_error = str(exc)

        out = dict(server_res)
        out["screen_refreshed"] = screen_refreshed
        if refresh_error:
            out["refresh_error"] = refresh_error
        return jsonify(out)

    @app.get("/api/creative/preview.png")
    def api_creative_preview():
        params = {
            k: str(v)
            for k, v in request.args.items()
            if k in (
                "display_source",
                "framing_mode",
                "painting_genre",
                "painting_enhance",
                "orientation",
                "art_style",
                "art_engine",
                "art_intensity",
                "art_ukiyoe_seal",
                "weather_enabled",
                "weather_show_badge",
                "weather_city",
            )
        }
        try:
            png_bytes = client.fetch_server_creative_preview(params)
            resp = Response(png_bytes, mimetype="image/png")
            resp.headers["Cache-Control"] = "no-store"
            return resp
        except Exception as exc:
            return jsonify({"error": str(exc)}), 502

    @app.get("/api/creative/weather")
    def api_creative_weather():
        city = str(request.args.get("city", "") or "").strip() or "上海"
        force = str(request.args.get("force", "1")).strip() in ("1", "true", "yes")
        try:
            return jsonify(client.probe_server_weather(city=city, force=force))
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 502

    @app.post("/api/config")
    def api_update_config():
        body: Dict[str, Any] = request.get_json(silent=True) or {}
        cfg = client.reload_config()
        if "server_url" in body:
            cfg["server_url"] = str(body["server_url"]).strip().rstrip("/")
        if "download_key" in body:
            cfg["download_key"] = str(body["download_key"]).strip()
        if "selection_mode" in body:
            sel = str(body["selection_mode"]).strip().lower()
            if sel not in VALID_SELECTION_MODES:
                return jsonify({"error": f"selection_mode 必须为 {VALID_SELECTION_MODES}"}), 400
            cfg["selection_mode"] = sel
        if "scheduled_mode" in body:
            sched = str(body["scheduled_mode"]).strip().lower()
            if sched not in VALID_SCHEDULED_MODES:
                return jsonify({"error": f"scheduled_mode 必须为 {VALID_SCHEDULED_MODES}"}), 400
            cfg["scheduled_mode"] = sched
        if "orientation" in body:
            orient = str(body["orientation"]).strip().lower()
            if orient not in VALID_ORIENTATIONS:
                return jsonify({"error": f"orientation 必须为 {VALID_ORIENTATIONS}"}), 400
            cfg["orientation"] = orient
        if "rotate_180" in body:
            cfg["rotate_180"] = bool(body["rotate_180"])
        if "skip_unchanged" in body:
            cfg["skip_unchanged"] = bool(body["skip_unchanged"])
        if "low_battery_skip_refresh" in body:
            cfg["low_battery_skip_refresh"] = bool(body["low_battery_skip_refresh"])

        save_client_config(cfg, client.config_path)
        client.reload_config()
        return jsonify(
            {
                "saved": True,
                "config": {
                    k: cfg[k]
                    for k in (
                        "server_url",
                        "orientation",
                        "rotate_180",
                        "selection_mode",
                        "scheduled_mode",
                        "low_battery_skip_refresh",
                    )
                },
            }
        )

    return app


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="InkTime PhotoPainter 本地轻量 Web 控制面板")
    parser.add_argument("-c", "--config", default=str(DEFAULT_CONFIG_PATH))
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--simulate", action="store_true", default=None)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    cfg_path = Path(args.config)
    app = create_app(config_path=cfg_path, simulate_override=True if args.simulate else None)
    client = InkTimePhotoPainterClient(config_path=cfg_path)
    host = args.host or str(client.cfg.get("web_host", "0.0.0.0"))
    port = args.port or int(client.cfg.get("web_port", 8088))
    logger.info("PhotoPainter Web 控制台启动: http://%s:%d/", host, port)
    app.run(host=host, port=port, debug=False, threaded=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
