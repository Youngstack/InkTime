#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Waveshare RPi Zero PhotoPainter 本地轻量控制面板（手机/局域网浏览器访问）：
- 一键切换横屏 (800x480) / 竖屏 (480x800)
- 一键换下一张今日照片、强制刷新、180° 倒置翻转、清屏保养
- 实时查看当前上屏预览图、INA219 电池电量/充放电状态、DS3231 RTC 状态
- 支持在线修改服务端地址、DOWNLOAD_KEY 与轮换模式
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
      --bg: #0e1015;
      --card: #171b24;
      --card2: #1e2430;
      --line: rgba(255,255,255,0.10);
      --text: #f3f5f8;
      --muted: #9aa4b2;
      --accent: #5b9dff;
      --ok: #38d39f;
      --warn: #f6c453;
      --danger: #f06a6a;
      --radius: 16px;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", system-ui, sans-serif;
      padding: 16px;
    }
    .wrap { max-width: 720px; margin: 0 auto 40px; }
    header { display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 14px; }
    h1 { font-size: 20px; margin: 0; }
    .badge {
      font-size: 12px; padding: 4px 10px; border-radius: 999px;
      background: rgba(91,157,255,0.16); color: var(--accent); border: 1px solid rgba(91,157,255,0.35);
    }
    .card {
      background: var(--card); border: 1px solid var(--line); border-radius: var(--radius);
      padding: 16px; margin-bottom: 14px;
    }
    .card-title { font-size: 14px; color: var(--muted); margin: 0 0 12px; font-weight: 600; }
    .preview-box {
      width: 100%; background: #0a0c10; border-radius: 12px; overflow: hidden;
      display: flex; justify-content: center; align-items: center; min-height: 180px;
      border: 1px solid var(--line);
    }
    .preview-box img { max-width: 100%; max-height: 440px; display: block; object-fit: contain; }
    .caption { margin-top: 10px; font-size: 15px; line-height: 1.5; }
    .meta-sub { margin-top: 4px; font-size: 12px; color: var(--muted); }
    .btn-grid {
      display: grid; grid-template-columns: repeat(2, 1fr); gap: 10px;
    }
    button {
      appearance: none; border: 1px solid var(--line); background: var(--card2); color: var(--text);
      border-radius: 12px; padding: 12px 14px; font-size: 14px; font-weight: 600; cursor: pointer;
      transition: transform .08s ease, background .15s ease, opacity .15s ease;
    }
    button:hover { background: #262e3e; }
    button:active { transform: scale(0.98); }
    button:disabled { opacity: 0.45; cursor: not-allowed; }
    button.primary { background: rgba(91,157,255,0.22); border-color: rgba(91,157,255,0.5); color: #dceaff; }
    button.danger { background: rgba(240,106,106,0.14); border-color: rgba(240,106,106,0.38); color: #ffd4d4; }
    .kv { display: grid; grid-template-columns: 110px 1fr; gap: 6px 10px; font-size: 13px; }
    .kv .k { color: var(--muted); }
    .bar-track { height: 8px; border-radius: 999px; background: rgba(255,255,255,0.09); overflow: hidden; margin-top: 8px; }
    .bar-fill { height: 100%; width: 0%; background: var(--ok); transition: width .3s ease; }
    .form-row { margin-bottom: 10px; }
    .form-row label { display: block; font-size: 12px; color: var(--muted); margin-bottom: 4px; }
    .form-row input, .form-row select {
      width: 100%; padding: 9px 11px; border-radius: 10px; border: 1px solid var(--line);
      background: #10131a; color: var(--text); font-size: 14px;
    }
    .toast {
      position: fixed; left: 50%; bottom: 20px; transform: translateX(-50%);
      background: #1f2737; color: #fff; border: 1px solid rgba(255,255,255,0.2);
      padding: 10px 16px; border-radius: 999px; font-size: 13px; display: none; z-index: 99;
      box-shadow: 0 10px 30px rgba(0,0,0,0.45);
    }
    .card-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px; gap: 10px; }
    .card-head .card-title { margin: 0; }
    .chip {
      font-size: 12px; font-weight: 600; padding: 3px 10px; border-radius: 999px;
      background: rgba(255,255,255,0.08); color: var(--muted); border: 1px solid var(--line);
    }
    .chip.running { background: rgba(91,157,255,0.18); color: #b8d6ff; border-color: rgba(91,157,255,0.45); }
    .chip.ok { background: rgba(56,211,159,0.16); color: #8ef0cb; border-color: rgba(56,211,159,0.4); }
    .chip.warn { background: rgba(246,196,83,0.16); color: #fae09b; border-color: rgba(246,196,83,0.4); }
    .chip.err { background: rgba(240,106,106,0.16); color: #ffb4b4; border-color: rgba(240,106,106,0.4); }
    .analyze-opts {
      display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
      gap: 10px; margin: 12px 0; font-size: 13px; color: var(--muted);
    }
    .analyze-opts label { display: inline-flex; align-items: center; gap: 6px; cursor: pointer; }
    .analyze-opts select {
      padding: 5px 8px; border-radius: 8px; border: 1px solid var(--line);
      background: #10131a; color: var(--text); font-size: 13px;
    }
    .log-details { margin-top: 12px; }
    .log-details summary { font-size: 12px; color: var(--muted); cursor: pointer; user-select: none; }
    .log-box {
      margin: 8px 0 0; padding: 10px 12px; border-radius: 10px; background: #0c0f15;
      border: 1px solid var(--line); color: #c7d0dd; font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 11.5px; line-height: 1.5; max-height: 200px; overflow-y: auto; white-space: pre-wrap; word-break: break-all;
    }
    .alert-banner {
      display: none; margin-bottom: 12px; padding: 10px 12px; border-radius: 10px;
      background: rgba(246,196,83,0.14); border: 1px solid rgba(246,196,83,0.42);
      color: #fbe3a3; font-size: 12.5px; line-height: 1.45;
    }
    .input-group { display: flex; gap: 8px; }
    .input-group input { flex: 1; }
    .input-group button { padding: 8px 12px; font-size: 12px; white-space: nowrap; }
    .typo-preview-wrap {
      background: #e8e8e8; border-radius: 10px; overflow-x: auto; border: 1px solid var(--line);
      padding: 6px; margin-bottom: 10px; min-height: 76px; display: flex; align-items: center; justify-content: center;
    }
    .typo-preview-wrap img {
      display: block; max-width: 100%; height: auto; image-rendering: pixelated; border-radius: 4px;
    }
    .typo-preview-wrap.zoom2 img { max-width: none; }
    .typo-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 10px; }
    .typo-desc { font-size: 12px; color: var(--muted); margin: -4px 0 10px; line-height: 1.45; }
    .btn-row-3 { display: grid; grid-template-columns: 1.4fr 1fr 1fr; gap: 8px; margin-top: 10px; }
    @media (max-width: 480px) {
      .btn-grid, .typo-grid, .btn-row-3 { grid-template-columns: 1fr; }
    }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <h1>InkTime · PhotoPainter</h1>
      <span class="badge" id="orientBadge">加载中...</span>
    </header>

    <div class="card">
      <div class="card-title">当前屏幕画面</div>
      <div class="preview-box">
        <img id="previewImg" src="/api/preview.png" alt="当前屏幕预览" onerror="this.style.display='none';" />
      </div>
      <div class="caption" id="photoCaption">尚未刷新照片</div>
      <div class="meta-sub" id="photoMeta"></div>
    </div>

    <div class="card">
      <div class="card-title">快捷操作（刷屏约需 12 秒）</div>
      <div class="btn-grid">
        <button class="primary" id="btnRandom" onclick="runAction('/api/random')">全库随机换一张</button>
        <button class="primary" id="btnToggleOrient" onclick="runAction('/api/toggle-orientation')">一键切换横/竖屏</button>
        <button id="btnNext" onclick="runAction('/api/next')">换下一张今日精选</button>
        <button id="btnRefresh" onclick="runAction('/api/refresh')">强制刷新今日精选</button>
        <button id="btnRotate180" onclick="runAction('/api/toggle-rotate180')">翻转 180°</button>
        <button id="btnRtcSync" onclick="runAction('/api/rtc/sync')">同步系统时间到 RTC</button>
        <button class="danger" id="btnClear" style="grid-column: 1 / -1;" onclick="if(confirm('确认清屏刷白？')) runAction('/api/clear')">清屏保养</button>
      </div>
    </div>

    <div class="card" id="creativeCard">
      <div class="card-head">
        <div class="card-title">艺术风格重绘 &amp; 懂天气选片（实时预览）</div>
        <span class="chip" id="creativeChip">加载中...</span>
      </div>
      <div class="preview-box" style="margin-bottom:10px; min-height:140px;">
        <img id="creativePreviewImg" alt="艺术风格与天气效果预览" style="image-rendering:pixelated;" onerror="this.style.display='none';" />
      </div>
      <div class="meta-sub" id="creativePreviewHint" style="margin:-4px 0 12px;">切换下方风格即刻预览 6 色墨水屏真实效果（预览走本地零费用）</div>

      <div class="typo-grid">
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
          <label>每日 AI 重绘上限（防误刷）</label>
          <select id="creativeAiLimit">
            <option value="1">每天最多 1 张</option>
            <option value="2" selected>每天最多 2 张（推荐）</option>
            <option value="4">每天最多 4 张</option>
            <option value="6">每天最多 6 张</option>
          </select>
        </div>
      </div>
      <div class="analyze-opts" id="creativeSealRow" style="margin:0 0 8px; display:none;">
        <label><input type="checkbox" id="chkUkiyoeSeal" checked onchange="onCreativeChange(true)" /> 浮世绘右下角加盖朱红落款小印</label>
      </div>
      <div class="typo-desc" id="creativeArtDesc"></div>

      <div style="border-top:1px solid var(--line); margin:12px 0; padding-top:12px;">
        <div class="analyze-opts" style="margin:0 0 10px;">
          <label style="color:var(--text); font-weight:600;">
            <input type="checkbox" id="chkWeatherEnabled" onchange="onCreativeChange(true)" /> 开启「懂天气选片」
          </label>
          <span id="weatherLiveBadge" style="font-size:12px; color:var(--ok);"></span>
        </div>
        <div id="weatherConfigBox" style="display:none;">
          <div class="typo-grid">
            <div class="form-row">
              <label>所在城市（免费免 Key 实时天气）</label>
              <div class="input-group">
                <input id="creativeWeatherCity" placeholder="例如：上海 / 北京 / 深圳" />
                <button type="button" id="btnTestWeather" onclick="probeWeather()">测天气</button>
              </div>
            </div>
            <div class="form-row">
              <label>选片策展方式</label>
              <select id="creativeWeatherMode"></select>
            </div>
          </div>
          <div class="analyze-opts" style="margin:0 0 8px;">
            <label><input type="checkbox" id="chkWeatherBadge" checked onchange="onCreativeChange(true)" /> 在相框底部日期旁附带今日天气（如 2025.3.22 · 上海 小雨 11°C）</label>
          </div>
          <div class="typo-desc" id="weatherSummaryDesc"></div>
        </div>
      </div>

      <div class="btn-row-3">
        <button class="primary" id="btnCreativeApply" onclick="saveCreative(true)">保存并刷上相框</button>
        <button id="btnCreativeSaveOnly" onclick="saveCreative(false)">仅保存配置</button>
        <button id="btnCreativeReset" onclick="resetCreative()">恢复原图默认</button>
      </div>
    </div>

    <div class="card" id="typoCard">
      <div class="card-head">
        <div class="card-title">文字与字体样式（实时预览）</div>
        <span class="chip" id="typoChip">加载中...</span>
      </div>
      <div class="typo-preview-wrap" id="typoPreviewWrap">
        <img id="typoPreviewImg" alt="底部文字效果预览" onerror="this.style.display='none';" />
      </div>
      <div class="analyze-opts" style="margin: 0 0 10px;">
        <label><input type="checkbox" id="chkTypoZoom2" onchange="updateTypoPreview()" /> 放大 2 倍看笔画细节（左右可拖动）</label>
        <span id="typoPreviewHint" style="font-size:12px;">调整下方选项即刻预览</span>
      </div>
      <div class="typo-grid">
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
      <div class="typo-desc" id="typoStyleDesc"></div>
      <div class="btn-row-3">
        <button class="primary" id="btnTypoApply" onclick="saveTypography(true)">保存并刷上相框</button>
        <button id="btnTypoSaveOnly" onclick="saveTypography(false)">仅保存配置</button>
        <button id="btnTypoReset" onclick="resetTypography()">恢复旧版默认</button>
      </div>
    </div>

    <div class="card" id="analyzeCard">
      <div class="card-head">
        <div class="card-title">相册入库与 AI 分析（Unraid 服务端）</div>
        <span class="chip" id="analyzeChip">检查中...</span>
      </div>
      <div class="kv">
        <div class="k">当前阶段</div><div id="analyzePhase">--</div>
        <div class="k">入库进度</div><div id="analyzeProgress">--</div>
        <div class="k">最新照片</div><div id="analyzeFile">--</div>
      </div>
      <div class="bar-track"><div class="bar-fill" id="analyzeBar"></div></div>
      <div class="analyze-opts">
        <label><input type="checkbox" id="chkAutoRender" checked /> 分析完成后自动刷新今日 6 色渲染</label>
        <label>并发
          <select id="selAnalyzeConc">
            <option value="1">1 线程</option>
            <option value="2" selected>2 线程（推荐）</option>
            <option value="4">4 线程</option>
          </select>
        </label>
      </div>
      <div class="btn-grid">
        <button class="primary" id="btnAnalyzeStart" onclick="startAnalyze()">扫描并分析新照片</button>
        <button class="danger" id="btnAnalyzeCancel" onclick="cancelAnalyze()" disabled>停止分析任务</button>
      </div>
      <details class="log-details">
        <summary>查看服务端实时分析日志</summary>
        <pre class="log-box" id="analyzeLogs">暂无日志</pre>
      </details>
    </div>

    <div class="card">
      <div class="card-head">
        <div class="card-title">硬件、网络与服务端健康状态</div>
        <span class="chip" id="serverChip">服务端检测中...</span>
      </div>
      <div class="alert-banner" id="healthAlert"></div>
      <div class="kv">
        <div class="k">电池电量</div><div id="upsPercent">--</div>
        <div class="k">电压 / 电流</div><div id="upsDetail">--</div>
        <div class="k">WiFi / 系统</div><div id="sysHealth">--</div>
        <div class="k">RTC 时钟</div><div id="rtcDetail">--</div>
        <div class="k">服务端渲染</div><div id="serverRender">--</div>
        <div class="k">最近刷新</div><div id="lastRefresh">--</div>
      </div>
      <div class="bar-track"><div class="bar-fill" id="upsBar"></div></div>
      <div class="btn-grid" style="margin-top:12px;">
        <button id="btnUploadLogs" onclick="uploadLogs()">上报诊断日志到服务端</button>
        <button id="btnOpenDeviceCenter" onclick="openDeviceCenter()">打开服务端日志中心</button>
      </div>
    </div>

    <div class="card">
      <div class="card-title">连接与显示设置</div>
      <div class="form-row">
        <label>InkTime 服务端地址（例如 http://192.168.1.109:8765）</label>
        <input id="cfgServerUrl" type="text" />
      </div>
      <div class="form-row">
        <label>下载口令（DOWNLOAD_KEY，默认隐藏防截图泄露）</label>
        <div class="input-group">
          <input id="cfgKey" type="password" autocomplete="off" />
          <button type="button" id="btnToggleKey" onclick="toggleKeyVisibility()">显示</button>
        </div>
      </div>
      <div class="form-row">
        <label>每日定时自动刷新策略（08:00 &amp; 开机）</label>
        <select id="cfgScheduledMode">
          <option value="daily">今日精选（历史上的今天 / 无匹配时跨相册高分混选）</option>
          <option value="random">全库随机（每天自动从全库抽近期未看过的新照片）</option>
        </select>
      </div>
      <div class="form-row">
        <label>今日精选轮播方式</label>
        <select id="cfgSelection">
          <option value="random">随机挑选（避免连续重复）</option>
          <option value="sequential">按顺序轮播</option>
        </select>
      </div>
      <div class="analyze-opts" style="margin-top:4px;">
        <label><input type="checkbox" id="chkLowBattSkip" checked /> 电池放电达低电阈值时自动跳过刷屏（防止欠压重启循环）</label>
      </div>
      <button class="primary" style="width:100%;" onclick="saveConfig()">保存配置</button>
    </div>
  </div>
  <div class="toast" id="toast"></div>

  <script>
    function showToast(msg, ms=2600) {
      const t = document.getElementById('toast');
      t.textContent = msg;
      t.style.display = 'block';
      clearTimeout(window.__toastTimer);
      window.__toastTimer = setTimeout(() => { t.style.display = 'none'; }, ms);
    }

    function setButtonsDisabled(disabled) {
      document.querySelectorAll('#btnRandom,#btnToggleOrient,#btnNext,#btnRefresh,#btnRotate180,#btnRtcSync,#btnClear')
        .forEach(b => b.disabled = disabled);
    }

    async function loadStatus() {
      try {
        const res = await fetch('/api/status');
        const data = await res.json();
        const isLand = data.orientation === 'landscape';
        const rotTxt = data.rotate_180 ? ' · 180°倒置' : '';
        document.getElementById('orientBadge').textContent =
          (isLand ? '横屏 800×480' : '竖屏 480×800') + rotTxt + (data.simulate ? ' · 仿真' : '');
        document.getElementById('btnToggleOrient').textContent =
          isLand ? '一键切换为竖屏 (480×800)' : '一键切换为横屏 (800×480)';
        document.getElementById('btnRotate180').textContent =
          data.rotate_180 ? '取消 180° 翻转（当前已翻转）' : '画面翻转 180°';

        const st = data.state || {};
        const pm = st.last_photo_meta || {};
        document.getElementById('photoCaption').textContent = pm.side || '（暂无文案）';
        const metaParts = [];
        if (pm.date) metaParts.push('拍摄：' + pm.date);
        if (pm.city) metaParts.push('地点：' + pm.city);
        if (st.last_mode === 'random') {
          const total = pm.total_library ? ('（全库共 ' + pm.total_library + ' 张）') : '';
          metaParts.push('来源：全库随机' + total);
        } else {
          if (st.last_index !== undefined) metaParts.push('今日序号：#' + st.last_index);
          if (st.last_source) metaParts.push('来源：' + (st.last_source === 'server' ? '今日精选' : '本地缓存'));
        }
        document.getElementById('photoMeta').textContent = metaParts.join(' · ');
        document.getElementById('lastRefresh').textContent = st.last_refresh_at || '暂无记录';

        const img = document.getElementById('previewImg');
        img.style.display = 'block';
        img.src = '/api/preview.png?t=' + Date.now();

        const ups = data.ups || {};
        if (ups.available) {
          const pct = Math.max(0, Math.min(100, Number(ups.percent || 0)));
          const stateMap = { charging: '充电中', external_full: '外接供电 / 已充满', discharging: '电池放电' };
          const chg = stateMap[ups.power_state] || (ups.is_charging ? '充电中' : '电池放电');
          document.getElementById('upsPercent').textContent = pct.toFixed(1) + '%（' + chg + '）';
          document.getElementById('upsDetail').textContent =
            Number(ups.bus_voltage_v || 0).toFixed(2) + ' V · ' +
            Number(ups.current_ma || 0).toFixed(0) + ' mA · ' +
            Number(ups.power_w || 0).toFixed(2) + ' W';
          const bar = document.getElementById('upsBar');
          bar.style.width = pct + '%';
          bar.style.background = pct <= 15 ? 'var(--danger)' : (pct <= 35 ? 'var(--warn)' : 'var(--ok)');
        } else {
          document.getElementById('upsPercent').textContent = '不可用（' + (ups.error || '未检测到 I2C') + '）';
          document.getElementById('upsDetail').textContent = '--';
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
      const renderEl = document.getElementById('serverRender');
      try {
        const res = await fetch('/api/server-stats');
        const d = await res.json();
        if (!res.ok || !d.reachable) throw new Error(d.error || '离线');
        chip.textContent = '服务端在线 · ' + (d.db_analyzed_count ?? 0) + ' 张';
        chip.className = 'chip ok';
        const parts = [];
        if (d.daily_generated_at) parts.push(d.daily_generated_at);
        if (d.daily_count) parts.push('共 ' + d.daily_count + ' 张');
        if (d.daily_fallback_diverse) parts.push('跨相册高分混选');
        else if (d.daily_used_md) parts.push('日期 ' + d.daily_used_md);
        renderEl.textContent = parts.join(' · ') || '尚未生成今日产物';
      } catch (e) {
        chip.textContent = '服务端离线';
        chip.className = 'chip warn';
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
      const base = (document.getElementById('cfgServerUrl').value || '').trim().replace(/\/+$/, '');
      if (!base) { showToast('请先配置 InkTime 服务端地址', 3000); return; }
      window.open(base + '/device', '_blank');
    }

    async function runAction(url, body=null) {
      setButtonsDisabled(true);
      showToast('正在执行，请稍候（刷屏约需 12 秒）...', 15000);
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

    async function saveConfig() {
      await runAction('/api/config', {
        server_url: document.getElementById('cfgServerUrl').value.trim(),
        download_key: document.getElementById('cfgKey').value.trim(),
        selection_mode: document.getElementById('cfgSelection').value,
        scheduled_mode: document.getElementById('cfgScheduledMode').value,
        low_battery_skip_refresh: document.getElementById('chkLowBattSkip').checked
      });
    }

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
      if (d.batch_total > 0) {
        progParts.push('本批 ' + (d.batch_done || 0) + '/' + d.batch_total);
      }
      if (d.overall_total > 0) {
        progParts.push('总计 ' + (d.overall_done || 0) + '/' + d.overall_total + ' (' + Number(d.percent || 0).toFixed(1) + '%)');
      } else if (d.db_analyzed_count !== undefined) {
        progParts.push('已入库 ' + d.db_analyzed_count + ' 张');
      }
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
        if (st === 'completed') {
          showToast(d.phase || '照片分析完成！', 4000);
          loadStatus();
        } else if (st === 'failed') {
          showToast('分析失败：' + (d.error || d.phase), 5000);
        } else if (st === 'canceled') {
          showToast('分析任务已停止', 3000);
        }
      }
      __prevAnalyzeStatus = st;

      if (isRunning) {
        if (!__analyzePollTimer) {
          __analyzePollTimer = setInterval(pollAnalyzeStatus, 2000);
        }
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
        if (__analyzePollTimer) {
          clearInterval(__analyzePollTimer);
          __analyzePollTimer = null;
        }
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
        if (res.status === 409) {
          showToast('已有分析任务正在运行，已同步进度', 3000);
          renderAnalyzeStatus(data);
          return;
        }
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
        if (!skipPreview && enabled && preset.default_weight && styleId === 'balanced_hd' && weightSel.value === 'bold') {
          weightSel.value = preset.default_weight;
        }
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
      img.onerror = () => {
        hint.textContent = '预览加载失败（请确认 Unraid 已升级到最新版）';
      };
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
        const fontOpts = [{value: 'auto', label: defLabel}].concat(
          (d.fonts || []).map(f => ({value: f.key, label: f.label}))
        );
        const metaOpts = [{value: 'same', label: '与正文一致'}].concat(
          (d.fonts || []).map(f => ({value: f.key, label: f.label}))
        );
        _fillSelect('typoCaptionFont', fontOpts, s.caption_font || 'auto');
        _fillSelect('typoMetaFont', metaOpts, s.meta_font || 'same');

        const activePreset = __typoPresets.find(x => x.id === (s.style_preset || 'legacy'));
        chip.textContent = activePreset ? activePreset.label.replace(/（.*）/, '') : '经典默认';
        chip.className = 'chip ' + (d.customized ? 'ok' : '');

        onTypoStyleChange(true);
        updateTypoPreview();
      } catch (e) {
        chip.textContent = '服务端未支持/离线';
        chip.className = 'chip warn';
        document.getElementById('typoStyleDesc').textContent = '请先将 Unraid 服务端升级到最新版后即可在此直接调节文字样式。';
      }
    }

    async function saveTypography(refreshScreen) {
      const btns = document.querySelectorAll('#btnTypoApply,#btnTypoSaveOnly,#btnTypoReset');
      btns.forEach(b => b.disabled = true);
      showToast(refreshScreen ? '正在保存、重新渲染并刷上墨水屏（约 15 秒）...' : '正在保存并重新渲染今日图片...', 20000);
      try {
        const payload = Object.assign({}, _collectTypoPayload(), {
          rerender: true,
          refresh_screen: !!refreshScreen,
        });
        const res = await fetch('/api/typography', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok || !data.ok) throw new Error(data.error || ('HTTP ' + res.status));
        if (refreshScreen && data.screen_refreshed) {
          showToast('文字样式已保存并刷上相框！', 3500);
        } else if (data.rerendered) {
          showToast('文字样式已保存，今日照片已按新样式重渲', 3500);
        } else {
          showToast('文字样式已保存', 3000);
        }
        await loadTypography();
        if (refreshScreen) {
          await loadStatus();
          loadServerStats();
        }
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
      } catch (e) {
        showToast('恢复失败：' + e.message, 4500);
      } finally {
        btns.forEach(b => b.disabled = false);
      }
    }

    let creativeCatalog = null;
    let creativePreviewTimer = null;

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

    function updateCreativeVisibility() {
      const style = document.getElementById('creativeStyle').value || 'none';
      const engine = document.getElementById('creativeEngine').value || 'local';
      const weatherOn = document.getElementById('chkWeatherEnabled').checked;
      const isStyled = style !== 'none';

      document.getElementById('creativeIntensityRow').style.display = isStyled ? '' : 'none';
      document.getElementById('creativeEngineRow').style.display = isStyled ? '' : 'none';
      document.getElementById('creativeAiLimitRow').style.display = (isStyled && engine === 'ai') ? '' : 'none';
      document.getElementById('creativeSealRow').style.display = (style === 'ukiyoe') ? '' : 'none';
      document.getElementById('weatherConfigBox').style.display = weatherOn ? '' : 'none';

      const styleObj = ((creativeCatalog && creativeCatalog.art_styles) || []).find(x => x.id === style);
      const engineObj = ((creativeCatalog && creativeCatalog.art_engines) || []).find(x => x.id === engine);
      const cache = (creativeCatalog && creativeCatalog.art_cache) || {};
      let desc = styleObj ? styleObj.desc : '';
      if (isStyled && engineObj) {
        desc += ' ' + engineObj.desc;
        if (engine === 'ai') {
          desc += '（已缓存 ' + (cache.cached_images || 0) + ' 张 AI 艺术图，今日已调用 ' + (cache.ai_used_today || 0) + ' 次）';
        }
      }
      document.getElementById('creativeArtDesc').textContent = desc;
    }

    function updateCreativePreview() {
      clearTimeout(creativePreviewTimer);
      creativePreviewTimer = setTimeout(() => {
        const q = new URLSearchParams({
          art_style: document.getElementById('creativeStyle').value || 'none',
          art_intensity: document.getElementById('creativeIntensity').value || 'medium',
          art_ukiyoe_seal: document.getElementById('chkUkiyoeSeal').checked ? '1' : '0',
          weather_enabled: document.getElementById('chkWeatherEnabled').checked ? '1' : '0',
          weather_show_badge: document.getElementById('chkWeatherBadge').checked ? '1' : '0',
          weather_city: document.getElementById('creativeWeatherCity').value.trim() || '上海',
          t: String(Date.now()),
        });
        const img = document.getElementById('creativePreviewImg');
        const hint = document.getElementById('creativePreviewHint');
        hint.textContent = '正在生成 6 色墨水屏预览...';
        img.onload = () => {
          img.style.display = 'block';
          hint.textContent = '所见即所得 800×480 六色预览（预览走本地零费用，点保存即应用到相框）';
        };
        img.onerror = () => {
          hint.textContent = '预览生成失败，请检查 Unraid 服务端连接';
        };
        img.src = '/api/creative/preview.png?' + q.toString();
      }, 150);
    }

    function onCreativeChange(refreshPreview) {
      updateCreativeVisibility();
      if (refreshPreview) updateCreativePreview();
    }

    async function loadCreative() {
      const chip = document.getElementById('creativeChip');
      try {
        const res = await fetch('/api/creative');
        const data = await res.json();
        if (!res.ok || !data.ok) throw new Error(data.error || ('HTTP ' + res.status));
        creativeCatalog = data;
        const s = data.settings || {};

        fillSimpleOptions('creativeStyle', data.art_styles, s.art_style || 'none');
        fillSimpleOptions('creativeIntensity', data.art_intensities, s.art_intensity || 'medium');
        fillSimpleOptions('creativeEngine', data.art_engines, s.art_engine || 'local');
        fillSimpleOptions('creativeWeatherMode', data.weather_modes, s.weather_ai_rerank ? 'ai' : 'local');
        document.getElementById('creativeAiLimit').value = String(s.art_ai_daily_limit || 2);
        document.getElementById('chkUkiyoeSeal').checked = s.art_ukiyoe_seal !== false;
        document.getElementById('chkWeatherEnabled').checked = !!s.weather_enabled;
        document.getElementById('creativeWeatherCity').value = s.weather_city || '上海';
        document.getElementById('chkWeatherBadge').checked = s.weather_show_badge !== false;

        const styleObj = (data.art_styles || []).find(x => x.id === (s.art_style || 'none'));
        const styleName = styleObj ? styleObj.label.split('（')[0] : '原图';
        const parts = [s.art_style && s.art_style !== 'none' ? styleName : '原图'];
        if (s.weather_enabled) parts.push('懂天气');
        chip.textContent = parts.join(' · ');
        chip.className = 'chip ' + ((s.art_style && s.art_style !== 'none') || s.weather_enabled ? 'ok' : '');

        const w = data.weather;
        const liveBadge = document.getElementById('weatherLiveBadge');
        if (w && w.badge) {
          liveBadge.textContent = w.badge + ' · ' + (w.theme_label || '');
        } else {
          liveBadge.textContent = '';
        }

        const latest = data.latest_creative || {};
        const sumEl = document.getElementById('weatherSummaryDesc');
        if (latest.weather_summary) {
          sumEl.textContent = '最近选片导语：' + latest.weather_summary;
        } else {
          sumEl.textContent = '开启后将结合今日真实天气与照片画面描述挑选最应景的回忆（离线自动回退原有选片）。';
        }

        updateCreativeVisibility();
        updateCreativePreview();
      } catch (e) {
        chip.textContent = '服务端未连接';
        chip.className = 'chip warn';
        document.getElementById('creativePreviewHint').textContent = '无法连接 Unraid 服务端：' + e.message;
      }
    }

    async function probeWeather() {
      const city = document.getElementById('creativeWeatherCity').value.trim() || '上海';
      const btn = document.getElementById('btnTestWeather');
      btn.disabled = true;
      showToast('正在查询 ' + city + ' 实时天气...', 6000);
      try {
        const res = await fetch('/api/creative/weather?city=' + encodeURIComponent(city) + '&force=1');
        const data = await res.json();
        if (!res.ok || !data.ok) throw new Error(data.error || ('HTTP ' + res.status));
        const w = data.weather || {};
        document.getElementById('weatherLiveBadge').textContent = (w.badge || city) + ' · ' + (w.theme_label || '');
        showToast('天气已同步：' + (w.badge || city), 3500);
        updateCreativePreview();
      } catch (e) {
        showToast('天气查询失败：' + e.message, 4500);
      } finally {
        btn.disabled = false;
      }
    }

    async function saveCreative(refreshScreen) {
      const btns = document.querySelectorAll('#btnCreativeApply,#btnCreativeSaveOnly,#btnCreativeReset');
      btns.forEach(b => b.disabled = true);
      showToast(refreshScreen ? '正在保存、按新风格重新渲染并刷上相框（约 15 秒）...' : '正在保存并重新渲染今日照片...', 25000);
      try {
        const payload = {
          art_style: document.getElementById('creativeStyle').value || 'none',
          art_intensity: document.getElementById('creativeIntensity').value || 'medium',
          art_engine: document.getElementById('creativeEngine').value || 'local',
          art_ukiyoe_seal: document.getElementById('chkUkiyoeSeal').checked,
          art_ai_daily_limit: Number(document.getElementById('creativeAiLimit').value || 2),
          weather_enabled: document.getElementById('chkWeatherEnabled').checked,
          weather_city: document.getElementById('creativeWeatherCity').value.trim() || '上海',
          weather_ai_rerank: document.getElementById('creativeWeatherMode').value !== 'local',
          weather_show_badge: document.getElementById('chkWeatherBadge').checked,
          rerender: true,
          refresh_screen: !!refreshScreen,
        };
        const res = await fetch('/api/creative', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok || !data.ok) throw new Error(data.error || ('HTTP ' + res.status));
        const fb = ((data.creative_result || {}).art_result || {}).fallback_reason || '';
        if (data.refresh_error) {
          showToast('配置已保存，但刷屏失败：' + data.refresh_error, 5500);
        } else if (data.rerender_error) {
          showToast('配置已保存，但重渲染失败：' + data.rerender_error, 5500);
        } else if (fb) {
          showToast((refreshScreen ? '已刷上相框（' : '已保存（') + fb + '）', 6000);
        } else {
          showToast(refreshScreen ? '风格与选片配置已保存并刷上相框' : '配置已保存并完成重渲染', 3500);
        }
        await loadCreative();
        if (refreshScreen) {
          await loadStatus();
          loadServerStats();
        }
      } catch (e) {
        showToast('保存创意配置失败：' + e.message, 4500);
      } finally {
        btns.forEach(b => b.disabled = false);
      }
    }

    async function resetCreative() {
      if (!confirm('确认关闭艺术风格与懂天气选片，恢复原图默认？')) return;
      const btns = document.querySelectorAll('#btnCreativeApply,#btnCreativeSaveOnly,#btnCreativeReset');
      btns.forEach(b => b.disabled = true);
      showToast('正在恢复原图默认并重新渲染...', 15000);
      try {
        const res = await fetch('/api/creative', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({reset: true, rerender: true, refresh_screen: false}),
        });
        const data = await res.json();
        if (!res.ok || !data.ok) throw new Error(data.error || ('HTTP ' + res.status));
        showToast('已恢复原图默认配置', 3000);
        await loadCreative();
      } catch (e) {
        showToast('恢复失败：' + e.message, 4500);
      } finally {
        btns.forEach(b => b.disabled = false);
      }
    }

    loadStatus();
    loadServerStats();
    loadCreative();
    loadTypography();
    pollAnalyzeStatus();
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
        # 仿真模式下回退展示 mock_epd_screen.png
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
