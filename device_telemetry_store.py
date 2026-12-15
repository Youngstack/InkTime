#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
InkTime 服务端树莓派运行日志与遥测存储 + 诊断面板 HTML：
- 持久化保存树莓派定期上报与关机前最后一次心跳/日志（device_latest.json + 滚动 200 条 device_history.jsonl）
- 即使树莓派离线、WiFi 掉线或低电自动关机，也可在 Unraid 的 /device 页面直观回溯最后上线时间、电量变化、信号强度与日志
"""

from __future__ import annotations

import datetime as dt
import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, List


MAX_REPORT_BYTES = 256 * 1024
MAX_HISTORY_ENTRIES = 200
ONLINE_THRESHOLD_SEC = 1800  # 30 分钟内有心跳视为在线


def _atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


class DeviceTelemetryStore:
    def __init__(self, logs_dir: Path, max_history: int = MAX_HISTORY_ENTRIES) -> None:
        self.logs_dir = Path(logs_dir)
        self.latest_path = self.logs_dir / "device_latest.json"
        self.history_path = self.logs_dir / "device_history.jsonl"
        self.max_history = max(10, int(max_history))
        self._lock = threading.Lock()

    def save_report(self, payload: Dict[str, Any], remote_ip: str = "") -> Dict[str, Any]:
        now = dt.datetime.now().astimezone()
        received_at = now.isoformat(timespec="seconds")

        record = dict(payload)
        record["received_at"] = received_at
        record["received_epoch"] = int(now.timestamp())
        if remote_ip:
            record["remote_ip"] = remote_ip

        ups = record.get("ups") if isinstance(record.get("ups"), dict) else {}
        sys_info = record.get("system") if isinstance(record.get("system"), dict) else {}
        client_st = record.get("client_state") if isinstance(record.get("client_state"), dict) else {}

        summary = {
            "received_at": received_at,
            "received_epoch": record["received_epoch"],
            "reported_at": str(record.get("reported_at") or ""),
            "event": str(record.get("event") or "heartbeat"),
            "hostname": str(record.get("hostname") or ""),
            "remote_ip": str(remote_ip or sys_info.get("ip_address") or ""),
            "battery_percent": ups.get("percent"),
            "bus_voltage_v": ups.get("bus_voltage_v"),
            "current_ma": ups.get("current_ma"),
            "power_state": ups.get("power_state", ""),
            "wifi_ssid": sys_info.get("wifi_ssid", ""),
            "wifi_signal_dbm": sys_info.get("wifi_signal_dbm"),
            "cpu_temp_c": sys_info.get("cpu_temp_c"),
            "uptime_human": sys_info.get("uptime_human", ""),
            "under_voltage_now": bool(sys_info.get("under_voltage_now", False)),
            "under_voltage_occurred": bool(sys_info.get("under_voltage_occurred", False)),
            "last_source": client_st.get("last_source", ""),
            "last_error": client_st.get("last_error", ""),
        }

        with self._lock:
            self.logs_dir.mkdir(parents=True, exist_ok=True)
            _atomic_write_json(self.latest_path, record)

            lines: List[str] = []
            if self.history_path.exists():
                try:
                    lines = [
                        ln for ln in self.history_path.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()
                    ]
                except Exception:
                    lines = []
            lines.append(json.dumps(summary, ensure_ascii=False))
            if len(lines) > self.max_history:
                lines = lines[-self.max_history :]
            tmp_hist = self.history_path.with_suffix(".jsonl.tmp")
            tmp_hist.write_text("\n".join(lines) + "\n", encoding="utf-8")
            os.replace(tmp_hist, self.history_path)

        return {
            "ok": True,
            "received_at": received_at,
            "event": summary["event"],
            "history_count": len(lines),
        }

    def get_latest_and_history(self, limit: int = 50) -> Dict[str, Any]:
        with self._lock:
            latest: Dict[str, Any] = {}
            if self.latest_path.exists():
                try:
                    latest = json.loads(self.latest_path.read_text(encoding="utf-8"))
                except Exception:
                    latest = {}

            history: List[Dict[str, Any]] = []
            if self.history_path.exists():
                try:
                    raw_lines = [
                        ln for ln in self.history_path.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()
                    ]
                    for ln in raw_lines[-max(1, int(limit)) :]:
                        try:
                            history.append(json.loads(ln))
                        except Exception:
                            continue
                except Exception:
                    history = []

        age_sec: int | None = None
        online = False
        if latest and latest.get("received_epoch"):
            try:
                age_sec = max(0, int(dt.datetime.now().timestamp()) - int(latest["received_epoch"]))
                last_event = str(latest.get("event") or "")
                online = (age_sec <= ONLINE_THRESHOLD_SEC) and (last_event != "low_battery_shutdown")
            except Exception:
                pass

        return {
            "has_report": bool(latest),
            "online": online,
            "age_sec": age_sec,
            "latest": latest,
            "history": list(reversed(history)),
        }


DEVICE_DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>InkTime · 树莓派远程诊断与日志中心</title>
  <style>
    :root {
      --bg: #0e1015; --card: #171b24; --line: rgba(255,255,255,0.10);
      --text: #f3f5f8; --muted: #9aa4b2; --accent: #5b9dff;
      --ok: #38d39f; --warn: #f6c453; --danger: #f06a6a; --radius: 16px;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0; padding: 18px; background: var(--bg); color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", system-ui, sans-serif;
    }
    .wrap { max-width: 960px; margin: 0 auto 40px; }
    header { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 16px; }
    h1 { font-size: 20px; margin: 0; }
    .nav { display: flex; gap: 10px; align-items: center; }
    a.link-btn, button {
      text-decoration: none; border: 1px solid var(--line); background: #1e2430; color: var(--text);
      padding: 8px 13px; border-radius: 10px; font-size: 13px; font-weight: 600; cursor: pointer;
    }
    .chip { font-size: 12px; font-weight: 700; padding: 5px 12px; border-radius: 999px; border: 1px solid var(--line); }
    .chip.ok { background: rgba(56,211,159,0.16); color: #8ef0cb; border-color: rgba(56,211,159,0.4); }
    .chip.warn { background: rgba(246,196,83,0.16); color: #fae09b; border-color: rgba(246,196,83,0.4); }
    .chip.err { background: rgba(240,106,106,0.16); color: #ffb4b4; border-color: rgba(240,106,106,0.4); }
    .card { background: var(--card); border: 1px solid var(--line); border-radius: var(--radius); padding: 16px; margin-bottom: 14px; }
    .card-title { font-size: 14px; color: var(--muted); font-weight: 600; margin: 0 0 12px; }
    .kv { display: grid; grid-template-columns: 120px 1fr; gap: 8px 12px; font-size: 13.5px; }
    .kv .k { color: var(--muted); }
    .alert { display: none; padding: 10px 12px; border-radius: 10px; margin-bottom: 12px; font-size: 13px;
      background: rgba(246,196,83,0.14); border: 1px solid rgba(246,196,83,0.42); color: #fbe3a3; }
    table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
    th, td { text-align: left; padding: 8px 6px; border-bottom: 1px solid var(--line); }
    th { color: var(--muted); font-weight: 600; }
    .table-wrap { overflow-x: auto; }
    pre.log {
      margin: 0; padding: 12px; border-radius: 10px; background: #0c0f15; border: 1px solid var(--line);
      color: #c8d2e0; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11.5px;
      line-height: 1.5; max-height: 360px; overflow-y: auto; white-space: pre-wrap; word-break: break-all;
    }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div>
        <h1>RPi PhotoPainter · 远程诊断与日志中心</h1>
      </div>
      <div class="nav">
        <span class="chip" id="onlineChip">加载中...</span>
        <button onclick="loadData()">刷新</button>
        <a class="link-btn" href="/review">返回相册审阅</a>
      </div>
    </header>

    <div class="card">
      <div class="card-title">树莓派最后一次上报快照（离线后依然可查）</div>
      <div class="alert" id="alertBox"></div>
      <div class="kv">
        <div class="k">最后上报</div><div id="lastSeen">--</div>
        <div class="k">触发事件</div><div id="lastEvent">--</div>
        <div class="k">电池 / 供电</div><div id="lastUps">--</div>
        <div class="k">WiFi / IP</div><div id="lastNet">--</div>
        <div class="k">温度 / 运行</div><div id="lastSys">--</div>
        <div class="k">最近刷屏</div><div id="lastRefresh">--</div>
      </div>
    </div>

    <div class="card">
      <div class="card-title">近期心跳与电量/信号轨迹（最新 50 条）</div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr><th>时间</th><th>事件</th><th>电量</th><th>电压/电流</th><th>WiFi 信号</th><th>温度</th><th>备注/异常</th></tr>
          </thead>
          <tbody id="histBody"><tr><td colspan="7" style="color:var(--muted)">暂无记录</td></tr></tbody>
        </table>
      </div>
    </div>

    <div class="card">
      <div class="card-title">最近上传的服务日志（systemd journal）</div>
      <pre class="log" id="journalLog">暂无日志</pre>
    </div>

    <div class="card">
      <div class="card-title">内核 WiFi / 供电日志摘要（dmesg）</div>
      <pre class="log" id="kernelLog">暂无内核日志</pre>
    </div>
  </div>
  <script>
    function fmtAge(sec) {
      if (sec === null || sec === undefined) return '';
      if (sec < 60) return sec + ' 秒前';
      if (sec < 3600) return Math.floor(sec / 60) + ' 分钟前';
      const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60);
      return h + ' 小时 ' + m + ' 分前';
    }
    const eventNames = {
      heartbeat: '定时心跳',
      scheduled_refresh: '定时/开机刷屏',
      scheduled_refresh_error: '⚠️ 定时刷屏失败',
      low_battery_shutdown: '⚠️ 低电量自动安全关机',
      manual: '手动上报',
    };
    async function loadData() {
      const res = await fetch('/api/device/latest');
      const d = await res.json();
      const chip = document.getElementById('onlineChip');
      if (!d.has_report) {
        chip.textContent = '尚无上报记录';
        chip.className = 'chip warn';
        return;
      }
      const latest = d.latest || {};
      const ev = latest.event || 'heartbeat';
      if (d.online) {
        chip.textContent = '在线 · ' + fmtAge(d.age_sec);
        chip.className = 'chip ok';
      } else if (ev === 'low_battery_shutdown') {
        chip.textContent = '低电安全关机 · ' + fmtAge(d.age_sec);
        chip.className = 'chip warn';
      } else {
        chip.textContent = '已离线 · 最后上报 ' + fmtAge(d.age_sec);
        chip.className = 'chip err';
      }

      const ups = latest.ups || {};
      const sys = latest.system || {};
      const st = latest.client_state || {};

      const alerts = [];
      if (ev === 'low_battery_shutdown') alerts.push('树莓派在最后一次上报时因电量过低主动执行了安全关机，插电重启即可恢复。');
      if (sys.under_voltage_now || sys.under_voltage_occurred) alerts.push('检测到树莓派供电欠压记录，请使用 5V/2A 独立充电头与短粗线。');
      if (st.last_error) alerts.push('客户端最近提示：' + st.last_error);
      const ab = document.getElementById('alertBox');
      if (alerts.length) { ab.textContent = alerts.join(' ｜ '); ab.style.display = 'block'; }
      else { ab.style.display = 'none'; }

      document.getElementById('lastSeen').textContent = (latest.received_at || '--') + '（' + fmtAge(d.age_sec) + '）';
      document.getElementById('lastEvent').textContent = eventNames[ev] || ev;
      document.getElementById('lastUps').textContent = ups.available
        ? (Number(ups.percent || 0).toFixed(1) + '% · ' + Number(ups.bus_voltage_v || 0).toFixed(2) + 'V · ' + Number(ups.current_ma || 0).toFixed(0) + 'mA · ' + (ups.power_state || ''))
        : '不可用';
      document.getElementById('lastNet').textContent =
        [sys.wifi_ssid ? ('SSID: ' + sys.wifi_ssid) : '', sys.wifi_signal_dbm != null ? (sys.wifi_signal_dbm + ' dBm') : '', latest.remote_ip || sys.ip_address || ''].filter(Boolean).join(' · ') || '--';
      document.getElementById('lastSys').textContent =
        [sys.cpu_temp_c != null ? (sys.cpu_temp_c + '°C') : '', sys.uptime_human ? ('运行 ' + sys.uptime_human) : ''].filter(Boolean).join(' · ') || '--';
      document.getElementById('lastRefresh').textContent =
        [st.last_refresh_at || '暂无', st.last_mode ? ('模式: ' + st.last_mode) : '', st.last_source ? ('来源: ' + st.last_source) : ''].filter(Boolean).join(' · ');

      const tbody = document.getElementById('histBody');
      const hist = d.history || [];
      if (!hist.length) {
        tbody.innerHTML = '<tr><td colspan="7" style="color:var(--muted)">暂无记录</td></tr>';
      } else {
        tbody.innerHTML = hist.map(h => {
          const pct = h.battery_percent != null ? (Number(h.battery_percent).toFixed(1) + '%') : '--';
          const vc = h.bus_voltage_v != null ? (Number(h.bus_voltage_v).toFixed(2) + 'V / ' + Number(h.current_ma || 0).toFixed(0) + 'mA') : '--';
          const rssi = h.wifi_signal_dbm != null ? (h.wifi_signal_dbm + ' dBm') : '--';
          const temp = h.cpu_temp_c != null ? (h.cpu_temp_c + '°C') : '--';
          const note = [h.under_voltage_now ? '欠压' : '', h.last_error || ''].filter(Boolean).join(' · ') || (h.power_state || '');
          return '<tr><td>' + (h.received_at || '') + '</td><td>' + (eventNames[h.event] || h.event) + '</td><td>' + pct + '</td><td>' + vc + '</td><td>' + rssi + '</td><td>' + temp + '</td><td>' + note + '</td></tr>';
        }).join('');
      }

      const logs = latest.logs || {};
      const jLines = logs.journal || [];
      const kLines = logs.kernel || [];
      document.getElementById('journalLog').textContent = jLines.length ? jLines.join('\\n') : '暂无 systemd 日志（可在树莓派重新执行 install_rpi.sh 赋予 systemd-journal 组权限）';
      document.getElementById('kernelLog').textContent = kLines.length ? kLines.join('\\n') : '暂无内核 WiFi/欠压告警日志';
    }
    loadData();
    setInterval(loadData, 30000);
  </script>
</body>
</html>
"""
