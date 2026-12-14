# -*- coding: utf-8 -*-
"""
树莓派端配置与运行状态持久化工具（原子写入，纯标准库，无额外依赖）。
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any, Dict

PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = PACKAGE_DIR / "client_config.json"

VALID_ORIENTATIONS = ("landscape", "portrait")
VALID_SELECTION_MODES = ("random", "sequential")
VALID_SCHEDULED_MODES = ("daily", "random")

DEFAULT_CONFIG: Dict[str, Any] = {
    "server_url": "http://127.0.0.1:8765",
    "download_key": "yourdownloadkey",
    "orientation": "landscape",
    "rotate_180": False,
    "selection_mode": "random",
    "scheduled_mode": "daily",
    "daily_photo_quantity": 5,
    "http_timeout_sec": 20.0,
    "http_retries": 3,
    "boot_network_wait_sec": 20,
    "skip_unchanged": True,
    "low_battery_skip_refresh": True,
    "telemetry_enabled": True,
    "telemetry_interval_sec": 900,
    "cache_dir": "./cache",
    "state_path": "./state.json",
    "lock_path": "/tmp/inktime_epd.lock",
    "simulate": False,
    "web_host": "0.0.0.0",
    "web_port": 8088,
    "ups": {
        "enabled": True,
        "i2c_bus": 1,
        "i2c_addr": 0x43,
        "low_battery_percent": 15.0,
        "low_voltage_v": 3.45,
        "consecutive_checks": 3,
        "poll_interval_sec": 60,
        "auto_shutdown": True,
    },
    "rtc": {
        "enabled": True,
        "i2c_bus": 1,
        "i2c_addr": 0x68,
    },
}


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    content = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, path)


def load_client_config(config_path: Path = DEFAULT_CONFIG_PATH) -> Dict[str, Any]:
    p = Path(config_path).expanduser().resolve()
    if not p.exists():
        example = PACKAGE_DIR / "client_config.example.json"
        if example.exists():
            raw = json.loads(example.read_text(encoding="utf-8"))
            cfg = _deep_merge(DEFAULT_CONFIG, raw)
        else:
            cfg = copy.deepcopy(DEFAULT_CONFIG)
    else:
        raw = json.loads(p.read_text(encoding="utf-8"))
        cfg = _deep_merge(DEFAULT_CONFIG, raw)

    # 规范化关键字段
    cfg["server_url"] = str(cfg.get("server_url", "")).strip().rstrip("/")
    cfg["download_key"] = str(cfg.get("download_key", "")).strip()
    orient = str(cfg.get("orientation", "landscape")).strip().lower()
    cfg["orientation"] = orient if orient in VALID_ORIENTATIONS else "landscape"
    cfg["rotate_180"] = bool(cfg.get("rotate_180", False))
    sel = str(cfg.get("selection_mode", "random")).strip().lower()
    cfg["selection_mode"] = sel if sel in VALID_SELECTION_MODES else "random"
    sched = str(cfg.get("scheduled_mode", "daily")).strip().lower()
    cfg["scheduled_mode"] = sched if sched in VALID_SCHEDULED_MODES else "daily"
    cfg["daily_photo_quantity"] = max(1, int(cfg.get("daily_photo_quantity", 5)))
    cfg["http_timeout_sec"] = max(1.0, float(cfg.get("http_timeout_sec", 20.0)))
    cfg["http_retries"] = max(1, int(cfg.get("http_retries", 3)))
    cfg["boot_network_wait_sec"] = max(0, int(cfg.get("boot_network_wait_sec", 20)))
    cfg["skip_unchanged"] = bool(cfg.get("skip_unchanged", True))
    cfg["low_battery_skip_refresh"] = bool(cfg.get("low_battery_skip_refresh", True))
    cfg["simulate"] = bool(cfg.get("simulate", False))
    return cfg


def save_client_config(cfg: Dict[str, Any], config_path: Path = DEFAULT_CONFIG_PATH) -> None:
    p = Path(config_path).expanduser().resolve()
    atomic_write_json(p, cfg)


def resolve_relative(base_file: Path, rel_or_abs: str) -> Path:
    p = Path(rel_or_abs).expanduser()
    if not p.is_absolute():
        p = (base_file.resolve().parent / p).resolve()
    return p


def load_state(state_path: Path) -> Dict[str, Any]:
    if not state_path.exists():
        return {}
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(state_path: Path, state: Dict[str, Any]) -> None:
    atomic_write_json(state_path, state)
