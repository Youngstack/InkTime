#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Waveshare RPi Zero PhotoPainter (7.3" E6) InkTime C/S 客户端：
- 从 InkTime 服务端按 DOWNLOAD_KEY 拉取当日 7.3" E6 六色 4bpp BIN 与元数据
- 支持横屏 (landscape) / 竖屏 (portrait) 一键无感切换，以及 180° 画面翻转
- 内置文件锁（防定时任务与 Web 面板并发抢占 SPI）、SHA-256 哈希去重（不重复刷屏）、本地离线缓存兜底
- 支持 --simulate 仿真模式，在无真机环境完整测试
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import logging
import random
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterator, Optional, Tuple

import requests

from .config_store import (
    DEFAULT_CONFIG_PATH,
    VALID_ORIENTATIONS,
    load_client_config,
    load_state,
    resolve_relative,
    save_client_config,
    save_state,
)
from .driver import EPD_4BPP_BYTES, create_epd

logger = logging.getLogger("inktime.rpi")


class InkTimePhotoPainterClient:
    def __init__(
        self,
        config_path: Path = DEFAULT_CONFIG_PATH,
        simulate_override: Optional[bool] = None,
    ) -> None:
        self.config_path = Path(config_path).expanduser().resolve()
        self.simulate_override = simulate_override
        self.cfg = load_client_config(self.config_path)

    def reload_config(self) -> Dict[str, Any]:
        self.cfg = load_client_config(self.config_path)
        return self.cfg

    @property
    def simulate(self) -> bool:
        if self.simulate_override is not None:
            return self.simulate_override
        return bool(self.cfg.get("simulate", False))

    @property
    def cache_dir(self) -> Path:
        return resolve_relative(self.config_path, str(self.cfg.get("cache_dir", "./cache")))

    @property
    def state_path(self) -> Path:
        return resolve_relative(self.config_path, str(self.cfg.get("state_path", "./state.json")))

    @property
    def lock_path(self) -> Path:
        return resolve_relative(self.config_path, str(self.cfg.get("lock_path", "/tmp/inktime_epd.lock")))

    @contextlib.contextmanager
    def _epd_lock(self) -> Iterator[None]:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.lock_path, "w", encoding="utf-8") as fp:
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fp.fileno(), fcntl.LOCK_UN)

    def _base_73e_url(self) -> str:
        server_url = self.cfg["server_url"].rstrip("/")
        key = self.cfg["download_key"]
        if not server_url or not key:
            raise RuntimeError("请先在 client_config.json 中配置 server_url 与 download_key")
        return f"{server_url}/static/inktime/{key}/73e"

    def _http_get(self, url: str) -> bytes:
        timeout = float(self.cfg["http_timeout_sec"])
        retries = int(self.cfg["http_retries"])
        last_err: Optional[Exception] = None
        for attempt in range(1, retries + 1):
            try:
                resp = requests.get(url, timeout=timeout)
                resp.raise_for_status()
                return resp.content
            except Exception as exc:
                last_err = exc
                logger.warning("HTTP GET 失败 (%d/%d) %s: %s", attempt, retries, url, exc)
                if attempt < retries:
                    time.sleep(min(2.0 * attempt, 5.0))
        assert last_err is not None
        raise last_err

    def _http_post_json(self, url: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        timeout = max(float(self.cfg["http_timeout_sec"]), 20.0)
        retries = int(self.cfg["http_retries"])
        last_err: Optional[Exception] = None
        for attempt in range(1, retries + 1):
            try:
                resp = requests.post(url, json=payload, timeout=timeout)
                resp.raise_for_status()
                return resp.json()
            except Exception as exc:
                last_err = exc
                logger.warning("HTTP POST 失败 (%d/%d) %s: %s", attempt, retries, url, exc)
                if attempt < retries:
                    time.sleep(min(2.0 * attempt, 5.0))
        assert last_err is not None
        raise last_err

    def _fetch_meta(self) -> Tuple[Optional[Dict[str, Any]], bool]:
        """拉取服务端 meta.json；失败时回退读取本地缓存。返回 (meta, from_server)。"""
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        cache_meta_path = self.cache_dir / "meta.json"
        url = f"{self._base_73e_url()}/meta.json"
        try:
            raw = self._http_get(url)
            meta = json.loads(raw.decode("utf-8"))
            cache_meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            return meta, True
        except Exception as exc:
            logger.warning("拉取服务端 meta.json 失败，尝试本地缓存: %s", exc)
            if cache_meta_path.exists():
                try:
                    return json.loads(cache_meta_path.read_text(encoding="utf-8")), False
                except Exception:
                    pass
            return None, False

    def _choose_index(
        self,
        count: int,
        state: Dict[str, Any],
        explicit_index: Optional[int] = None,
        advance: bool = False,
    ) -> int:
        count = max(1, count)
        if explicit_index is not None:
            return explicit_index % count

        last_idx = state.get("last_index")
        if advance or self.cfg["selection_mode"] == "sequential":
            if isinstance(last_idx, int):
                return (last_idx + 1) % count
            return 0

        # random 模式：多张候选时尽量避免连续抽到同一张
        if count > 1 and isinstance(last_idx, int) and 0 <= last_idx < count:
            choices = [i for i in range(count) if i != last_idx]
            return random.choice(choices)
        return random.randrange(count)

    def _cache_bin_path(self, orientation: str, idx: int) -> Path:
        return self.cache_dir / f"{orientation}_photo_{idx}.bin"

    def _cache_png_path(self, orientation: str, idx: int) -> Path:
        return self.cache_dir / f"{orientation}_photo_{idx}.png"

    def _fetch_bin_and_preview(
        self,
        orientation: str,
        idx: int,
    ) -> Tuple[bytes, str]:
        """拉取指定方向与索引的 4bpp BIN（并顺便缓存预览 PNG），失败时回退本地缓存。"""
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        bin_cache = self._cache_bin_path(orientation, idx)
        png_cache = self._cache_png_path(orientation, idx)

        base_url = self._base_73e_url()
        bin_url = f"{base_url}/{orientation}/photo_{idx}.bin"
        png_url = f"{base_url}/{orientation}/photo_{idx}.png"

        try:
            raw_bin = self._http_get(bin_url)
            if len(raw_bin) != EPD_4BPP_BYTES:
                raise ValueError(f"服务端 BIN 大小异常: {len(raw_bin)} != {EPD_4BPP_BYTES}")
            bin_cache.write_bytes(raw_bin)

            # 预览 PNG 仅用于本地 Web 控制页展示，拉取失败不影响刷屏
            try:
                raw_png = self._http_get(png_url)
                if raw_png:
                    png_cache.write_bytes(raw_png)
            except Exception as png_exc:
                logger.debug("缓存预览 PNG 跳过: %s", png_exc)

            return raw_bin, "server"
        except Exception as exc:
            logger.warning("拉取服务端 BIN 失败 (%s)，尝试本地缓存: %s", bin_url, exc)
            if bin_cache.exists() and bin_cache.stat().st_size == EPD_4BPP_BYTES:
                return bin_cache.read_bytes(), "cache"

            # 尝试同方向任意已有缓存
            for fallback in sorted(self.cache_dir.glob(f"{orientation}_photo_*.bin")):
                if fallback.stat().st_size == EPD_4BPP_BYTES:
                    logger.warning("使用本地兜底缓存: %s", fallback.name)
                    return fallback.read_bytes(), "cache"

            raise RuntimeError(f"无法从服务端获取图片且本地无 {orientation} 缓存: {exc}") from exc

    @staticmethod
    def _effective_hash(raw_bin: bytes, rotate_180: bool) -> str:
        h = hashlib.sha256()
        h.update(raw_bin)
        h.update(b"|rot180=1" if rotate_180 else b"|rot180=0")
        return h.hexdigest()

    def _check_battery_safe_for_refresh(self, force: bool = False) -> Optional[Dict[str, Any]]:
        """
        防欠压重启循环保护：未强制刷屏且启用低电保护时，若正处于电池放电且电量/电压已达低电阈值，
        则跳过本次 700mA 峰值刷屏以保护电池与文件系统。
        """
        if force or not bool(self.cfg.get("low_battery_skip_refresh", True)):
            return None
        ups_cfg = self.cfg.get("ups", {})
        if not bool(ups_cfg.get("enabled", True)):
            return None
        try:
            from .hardware import read_ups_status

            reading = read_ups_status(
                i2c_bus=int(ups_cfg.get("i2c_bus", 1)),
                addr=int(ups_cfg.get("i2c_addr", 0x43)),
                enabled=True,
            )
            if not reading.available or reading.is_charging or reading.power_state != "discharging":
                return None
            low_pct = float(ups_cfg.get("low_battery_percent", 15.0))
            low_v = float(ups_cfg.get("low_voltage_v", 3.45))
            if reading.percent <= low_pct or reading.bus_voltage_v <= low_v:
                return {
                    "percent": reading.percent,
                    "bus_voltage_v": reading.bus_voltage_v,
                    "low_battery_percent": low_pct,
                    "low_voltage_v": low_v,
                }
        except Exception as exc:
            logger.debug("低电刷屏保护检测跳过: %s", exc)
        return None

    def refresh(
        self,
        index: Optional[int] = None,
        force: bool = False,
        advance: bool = False,
    ) -> Dict[str, Any]:
        """执行一次完整拉取并刷屏流程。"""
        with self._epd_lock():
            self.reload_config()
            state = load_state(self.state_path)
            orientation = self.cfg["orientation"]
            rotate_180 = bool(self.cfg["rotate_180"])

            low_info = self._check_battery_safe_for_refresh(force=force)
            if low_info is not None:
                now_str = dt.datetime.now().isoformat(timespec="seconds")
                msg = (
                    f"电池低电量保护跳过刷屏 ({low_info['percent']:.1f}% / {low_info['bus_voltage_v']:.2f}V)，"
                    "请插电后重试"
                )
                logger.warning(msg)
                state["last_checked_at"] = now_str
                state["last_error"] = msg
                save_state(self.state_path, state)
                return {
                    "refreshed": False,
                    "skipped_low_battery": True,
                    "orientation": orientation,
                    "rotate_180": rotate_180,
                    "battery": low_info,
                }

            meta, _ = self._fetch_meta()
            count = int(meta.get("count", self.cfg["daily_photo_quantity"])) if meta else int(self.cfg["daily_photo_quantity"])
            chosen_idx = self._choose_index(count, state, explicit_index=index, advance=advance)

            photo_meta: Dict[str, Any] = {}
            if meta and isinstance(meta.get("photos"), list):
                for p in meta["photos"]:
                    if p.get("index") == chosen_idx:
                        photo_meta = p
                        break

            try:
                raw_bin, source = self._fetch_bin_and_preview(orientation, chosen_idx)
                eff_hash = self._effective_hash(raw_bin, rotate_180)
                now_str = dt.datetime.now().isoformat(timespec="seconds")

                if (
                    not force
                    and self.cfg["skip_unchanged"]
                    and state.get("last_displayed_hash") == eff_hash
                ):
                    logger.info(
                        "画面未变化（orientation=%s, idx=%d, hash=%s），跳过刷屏保护屏幕寿命",
                        orientation,
                        chosen_idx,
                        eff_hash[:12],
                    )
                    state["last_checked_at"] = now_str
                    state["last_error"] = ""
                    save_state(self.state_path, state)
                    return {
                        "refreshed": False,
                        "skipped_unchanged": True,
                        "orientation": orientation,
                        "rotate_180": rotate_180,
                        "index": chosen_idx,
                        "source": source,
                        "hash": eff_hash,
                        "photo": photo_meta,
                    }

                logger.info(
                    "开始刷屏: orientation=%s, rotate_180=%s, idx=%d/%d, source=%s, simulate=%s",
                    orientation,
                    rotate_180,
                    chosen_idx,
                    count,
                    source,
                    self.simulate,
                )
                with create_epd(simulate=self.simulate, mock_output_dir=self.cache_dir / "mock_epd") as epd:
                    epd.display_4bpp(raw_bin, rotate_180=rotate_180)

                state.update(
                    {
                        "last_mode": "daily",
                        "last_index": chosen_idx,
                        "last_count": count,
                        "last_orientation": orientation,
                        "last_rotate_180": rotate_180,
                        "last_displayed_hash": eff_hash,
                        "last_refresh_at": now_str,
                        "last_checked_at": now_str,
                        "last_source": source,
                        "last_photo_meta": photo_meta,
                        "last_preview_file": str(self._cache_png_path(orientation, chosen_idx)),
                        "last_error": "",
                    }
                )
                save_state(self.state_path, state)
                return {
                    "refreshed": True,
                    "skipped_unchanged": False,
                    "mode": "daily",
                    "orientation": orientation,
                    "rotate_180": rotate_180,
                    "index": chosen_idx,
                    "source": source,
                    "hash": eff_hash,
                    "photo": photo_meta,
                }
            except Exception as exc:
                state["last_error"] = str(exc)
                state["last_checked_at"] = dt.datetime.now().isoformat(timespec="seconds")
                save_state(self.state_path, state)
                raise

    def _cache_random_bin_path(self, orientation: str) -> Path:
        return self.cache_dir / f"{orientation}_random.bin"

    def _cache_random_png_path(self, orientation: str) -> Path:
        return self.cache_dir / f"{orientation}_random.png"

    def _fetch_random_bin_and_preview(self, orientation: str) -> Tuple[bytes, str]:
        """拉取服务端最新按需随机渲染的 random.bin 与 random.png，失败时回退本地随机缓存。"""
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        bin_cache = self._cache_random_bin_path(orientation)
        png_cache = self._cache_random_png_path(orientation)

        base_url = self._base_73e_url()
        bin_url = f"{base_url}/{orientation}/random.bin"
        png_url = f"{base_url}/{orientation}/random.png"

        try:
            raw_bin = self._http_get(bin_url)
            if len(raw_bin) != EPD_4BPP_BYTES:
                raise ValueError(f"服务端随机 BIN 大小异常: {len(raw_bin)} != {EPD_4BPP_BYTES}")
            bin_cache.write_bytes(raw_bin)

            try:
                raw_png = self._http_get(png_url)
                if raw_png:
                    png_cache.write_bytes(raw_png)
            except Exception as png_exc:
                logger.debug("缓存随机预览 PNG 跳过: %s", png_exc)

            return raw_bin, "server_random"
        except Exception as exc:
            logger.warning("拉取服务端 random.bin 失败 (%s)，尝试本地缓存: %s", bin_url, exc)
            if bin_cache.exists() and bin_cache.stat().st_size == EPD_4BPP_BYTES:
                return bin_cache.read_bytes(), "cache"
            raise RuntimeError(f"无法获取随机图片且本地无 {orientation} 缓存: {exc}") from exc

    def _refresh_current_random(self, force: bool = True) -> Dict[str, Any]:
        """在不重新抽片的前提下，以当前配置方向/旋转重新刷屏当前随机照片。"""
        with self._epd_lock():
            self.reload_config()
            state = load_state(self.state_path)
            orientation = self.cfg["orientation"]
            rotate_180 = bool(self.cfg["rotate_180"])
            photo_meta = dict(state.get("last_photo_meta") or {})

            try:
                raw_bin, source = self._fetch_random_bin_and_preview(orientation)
                eff_hash = self._effective_hash(raw_bin, rotate_180)
                now_str = dt.datetime.now().isoformat(timespec="seconds")

                if (
                    not force
                    and self.cfg["skip_unchanged"]
                    and state.get("last_displayed_hash") == eff_hash
                ):
                    state["last_checked_at"] = now_str
                    state["last_error"] = ""
                    save_state(self.state_path, state)
                    return {
                        "refreshed": False,
                        "skipped_unchanged": True,
                        "mode": "random",
                        "orientation": orientation,
                        "rotate_180": rotate_180,
                        "photo_id": state.get("last_photo_id", ""),
                        "source": source,
                        "hash": eff_hash,
                        "photo": photo_meta,
                    }

                with create_epd(simulate=self.simulate, mock_output_dir=self.cache_dir / "mock_epd") as epd:
                    epd.display_4bpp(raw_bin, rotate_180=rotate_180)

                state.update(
                    {
                        "last_mode": "random",
                        "last_orientation": orientation,
                        "last_rotate_180": rotate_180,
                        "last_displayed_hash": eff_hash,
                        "last_refresh_at": now_str,
                        "last_checked_at": now_str,
                        "last_source": source,
                        "last_photo_meta": photo_meta,
                        "last_preview_file": str(self._cache_random_png_path(orientation)),
                        "last_error": "",
                    }
                )
                save_state(self.state_path, state)
                return {
                    "refreshed": True,
                    "skipped_unchanged": False,
                    "mode": "random",
                    "orientation": orientation,
                    "rotate_180": rotate_180,
                    "photo_id": state.get("last_photo_id", ""),
                    "source": source,
                    "hash": eff_hash,
                    "photo": photo_meta,
                }
            except Exception as exc:
                state["last_error"] = str(exc)
                state["last_checked_at"] = dt.datetime.now().isoformat(timespec="seconds")
                save_state(self.state_path, state)
                raise

    def random_photo(self) -> Dict[str, Any]:
        """请求服务端从全库随机抽一张近期未重复的照片实时渲染并立即刷屏。"""
        with self._epd_lock():
            self.reload_config()
            state = load_state(self.state_path)
            orientation = self.cfg["orientation"]
            rotate_180 = bool(self.cfg["rotate_180"])
            recent_ids = [str(x) for x in (state.get("recent_random_ids") or []) if str(x)]

            try:
                random_url = f"{self._base_73e_url()}/random"
                meta = self._http_post_json(random_url, {"exclude": recent_ids})
                photo_id = str(meta.get("photo_id") or "")
                total_library = int(meta.get("total_library") or 0)

                raw_bin, source = self._fetch_random_bin_and_preview(orientation)
                eff_hash = self._effective_hash(raw_bin, rotate_180)
                now_str = dt.datetime.now().isoformat(timespec="seconds")

                logger.info(
                    "开始刷屏(全库随机): orientation=%s, rotate_180=%s, photo_id=%s, library=%d, simulate=%s",
                    orientation,
                    rotate_180,
                    photo_id,
                    total_library,
                    self.simulate,
                )
                with create_epd(simulate=self.simulate, mock_output_dir=self.cache_dir / "mock_epd") as epd:
                    epd.display_4bpp(raw_bin, rotate_180=rotate_180)

                # 维护最近已看队列，最多记录 50 张；若已遍历完整库则自动开启新一轮（仅排除当前这张）
                new_recent = [x for x in recent_ids if x != photo_id]
                if photo_id:
                    new_recent.append(photo_id)
                if total_library > 1 and len(new_recent) >= total_library:
                    new_recent = [photo_id] if photo_id else []
                elif len(new_recent) > 50:
                    new_recent = new_recent[-50:]

                photo_meta: Dict[str, Any] = {
                    "photo_id": photo_id,
                    "date": meta.get("date", ""),
                    "md": meta.get("md", ""),
                    "memory": meta.get("memory"),
                    "city": meta.get("city", ""),
                    "side": meta.get("side", ""),
                    "total_library": total_library,
                }
                state.update(
                    {
                        "last_mode": "random",
                        "last_photo_id": photo_id,
                        "recent_random_ids": new_recent,
                        "last_orientation": orientation,
                        "last_rotate_180": rotate_180,
                        "last_displayed_hash": eff_hash,
                        "last_refresh_at": now_str,
                        "last_checked_at": now_str,
                        "last_source": source,
                        "last_photo_meta": photo_meta,
                        "last_preview_file": str(self._cache_random_png_path(orientation)),
                        "last_error": "",
                    }
                )
                save_state(self.state_path, state)
                return {
                    "refreshed": True,
                    "skipped_unchanged": False,
                    "mode": "random",
                    "orientation": orientation,
                    "rotate_180": rotate_180,
                    "photo_id": photo_id,
                    "total_library": total_library,
                    "source": source,
                    "hash": eff_hash,
                    "photo": photo_meta,
                }
            except Exception as exc:
                state["last_error"] = str(exc)
                state["last_checked_at"] = dt.datetime.now().isoformat(timespec="seconds")
                save_state(self.state_path, state)
                raise

    def next_photo(self) -> Dict[str, Any]:
        """切换到今日下一张候选照片并立即刷屏。"""
        return self.refresh(index=None, force=True, advance=True)

    def set_orientation(self, orientation: str, refresh_now: bool = True) -> Dict[str, Any]:
        """切换横屏/竖屏并持久化；默认立即用同一张照片刷新屏幕。"""
        orient = orientation.strip().lower()
        if orient not in VALID_ORIENTATIONS:
            raise ValueError(f"非法方向 {orientation}，仅支持 {VALID_ORIENTATIONS}")

        self.reload_config()
        self.cfg["orientation"] = orient
        save_client_config(self.cfg, self.config_path)
        logger.info("屏幕方向已切换为: %s", orient)

        if not refresh_now:
            return {"orientation": orient, "refreshed": False}

        state = load_state(self.state_path)
        if state.get("last_mode") == "random":
            return self._refresh_current_random(force=True)
        current_idx = state.get("last_index")
        return self.refresh(index=current_idx if isinstance(current_idx, int) else 0, force=True)

    def toggle_orientation(self, refresh_now: bool = True) -> Dict[str, Any]:
        """一键在 landscape（横屏）与 portrait（竖屏）之间切换。"""
        self.reload_config()
        new_orient = "portrait" if self.cfg["orientation"] == "landscape" else "landscape"
        return self.set_orientation(new_orient, refresh_now=refresh_now)

    def toggle_rotate_180(self, refresh_now: bool = True) -> Dict[str, Any]:
        """一键切换 180° 倒置翻转并持久化。"""
        self.reload_config()
        new_rot = not bool(self.cfg.get("rotate_180", False))
        self.cfg["rotate_180"] = new_rot
        save_client_config(self.cfg, self.config_path)
        logger.info("画面 180° 翻转状态已切换为: %s", new_rot)

        if not refresh_now:
            return {"rotate_180": new_rot, "refreshed": False}

        state = load_state(self.state_path)
        if state.get("last_mode") == "random":
            return self._refresh_current_random(force=True)
        current_idx = state.get("last_index")
        return self.refresh(index=current_idx if isinstance(current_idx, int) else 0, force=True)

    def clear_screen(self) -> Dict[str, Any]:
        """清屏保养（刷白）并重置已显示哈希。"""
        with self._epd_lock():
            self.reload_config()
            with create_epd(simulate=self.simulate, mock_output_dir=self.cache_dir / "mock_epd") as epd:
                epd.clear()
            state = load_state(self.state_path)
            state["last_displayed_hash"] = ""
            state["last_cleared_at"] = dt.datetime.now().isoformat(timespec="seconds")
            save_state(self.state_path, state)
            return {"cleared": True}

    def _wait_for_server_ready(self, max_wait_sec: int) -> bool:
        """开机后等待 2.4GHz WiFi DHCP 就绪与服务端可达，避免过早降级本地缓存。"""
        wait_sec = max(0, int(max_wait_sec))
        if wait_sec <= 0:
            return True
        server_url = self.cfg.get("server_url", "").rstrip("/")
        if not server_url:
            return False
        deadline = time.monotonic() + wait_sec
        probe_url = f"{server_url}/healthz"
        fallback_url = f"{self._base_73e_url()}/meta.json"
        while True:
            for url in (probe_url, fallback_url):
                try:
                    resp = requests.get(url, timeout=2.0)
                    if resp.status_code < 500:
                        return True
                except Exception:
                    pass
            if time.monotonic() >= deadline:
                logger.warning("等待服务端就绪超时 (%ds)，继续执行并允许离线缓存降级", wait_sec)
                return False
            time.sleep(2.0)

    def scheduled_refresh(self, wait_network_sec: Optional[int] = None) -> Dict[str, Any]:
        """
        定时/开机刷屏入口：
        1. 若电量过低且处于电池放电，直接跳过防止欠压重启循环
        2. 可选等待 WiFi 与服务端就绪
        3. 按 scheduled_mode（daily 今日精选 / random 全库随机）执行刷新
        """
        self.reload_config()
        low_info = self._check_battery_safe_for_refresh(force=False)
        if low_info is not None:
            state = load_state(self.state_path)
            now_str = dt.datetime.now().isoformat(timespec="seconds")
            msg = (
                f"电池低电量保护跳过定时刷屏 ({low_info['percent']:.1f}% / {low_info['bus_voltage_v']:.2f}V)"
            )
            logger.warning(msg)
            state["last_checked_at"] = now_str
            state["last_error"] = msg
            save_state(self.state_path, state)
            return {
                "refreshed": False,
                "skipped_low_battery": True,
                "orientation": self.cfg["orientation"],
                "rotate_180": self.cfg["rotate_180"],
                "battery": low_info,
            }

        wait_sec = (
            int(wait_network_sec)
            if wait_network_sec is not None
            else int(self.cfg.get("boot_network_wait_sec", 20))
        )
        server_ok = self._wait_for_server_ready(wait_sec)

        mode = self.cfg.get("scheduled_mode", "daily")
        res: Optional[Dict[str, Any]] = None
        err_msg = ""
        try:
            if mode == "random" and server_ok:
                try:
                    res = self.random_photo()
                except Exception as exc:
                    logger.warning("定时全库随机拉取失败，回退今日精选/本地缓存: %s", exc)
                    res = self.refresh(index=None, force=False)
            else:
                res = self.refresh(index=None, force=False)
            return res
        except Exception as exc:
            err_msg = str(exc)
            raise
        finally:
            if bool(self.cfg.get("telemetry_enabled", True)):
                event = "scheduled_refresh_error" if err_msg else "scheduled_refresh"
                extra = {"error": err_msg} if err_msg else (res or {})
                self.upload_diagnostics(event=event, extra=extra, include_logs=True)

    def upload_diagnostics(
        self,
        event: str = "manual",
        extra: Optional[Dict[str, Any]] = None,
        include_logs: bool = True,
    ) -> Dict[str, Any]:
        """主动向 InkTime 服务端上报当前硬件健康快照与近期运行日志。"""
        from .hardware import upload_device_report

        return upload_device_report(
            config_path=self.config_path,
            event=event,
            extra=extra,
            include_logs=include_logs,
        )

    def get_server_stats(self) -> Dict[str, Any]:
        """轻量查询服务端状态与最近一次每日渲染信息（短超时，不阻塞面板）。"""
        self.reload_config()
        try:
            url = f"{self._base_73e_url()}/stats"
            resp = requests.get(url, timeout=3.0)
            resp.raise_for_status()
            data = resp.json()
            data["reachable"] = True
            return data
        except Exception as exc:
            return {"reachable": False, "ok": False, "error": str(exc)}

    def get_status(self, include_server_stats: bool = False) -> Dict[str, Any]:
        self.reload_config()
        state = load_state(self.state_path)
        from .hardware import read_rtc_status, read_system_health, read_ups_status

        ups_cfg = self.cfg.get("ups", {})
        rtc_cfg = self.cfg.get("rtc", {})
        ups = read_ups_status(
            i2c_bus=int(ups_cfg.get("i2c_bus", 1)),
            addr=int(ups_cfg.get("i2c_addr", 0x43)),
            enabled=bool(ups_cfg.get("enabled", True)),
        ).to_dict()
        rtc = read_rtc_status(
            i2c_bus=int(rtc_cfg.get("i2c_bus", 1)),
            addr=int(rtc_cfg.get("i2c_addr", 0x68)),
            enabled=bool(rtc_cfg.get("enabled", True)),
        )
        out: Dict[str, Any] = {
            "config_path": str(self.config_path),
            "server_url": self.cfg["server_url"],
            "orientation": self.cfg["orientation"],
            "rotate_180": self.cfg["rotate_180"],
            "selection_mode": self.cfg["selection_mode"],
            "scheduled_mode": self.cfg.get("scheduled_mode", "daily"),
            "low_battery_skip_refresh": bool(self.cfg.get("low_battery_skip_refresh", True)),
            "simulate": self.simulate,
            "state": state,
            "ups": ups,
            "rtc": rtc,
            "system": read_system_health(),
        }
        if include_server_stats:
            out["server_stats"] = self.get_server_stats()
        return out

    def start_server_analyze(
        self,
        concurrency: int = 2,
        auto_render: bool = True,
    ) -> Tuple[int, Dict[str, Any]]:
        """触发服务端后台照片扫描与 AI 分析任务，返回 (http_status, json_body)。"""
        self.reload_config()
        url = f"{self._base_73e_url()}/analyze/start"
        timeout = max(float(self.cfg["http_timeout_sec"]), 10.0)
        resp = requests.post(
            url,
            json={"concurrency": int(concurrency), "auto_render": bool(auto_render)},
            timeout=timeout,
        )
        if resp.status_code not in (200, 409):
            resp.raise_for_status()
        return resp.status_code, resp.json()

    def get_server_analyze_status(self) -> Dict[str, Any]:
        """查询服务端后台照片分析任务实时进度。"""
        self.reload_config()
        url = f"{self._base_73e_url()}/analyze/status"
        timeout = min(max(float(self.cfg["http_timeout_sec"]), 5.0), 10.0)
        resp = requests.get(url, timeout=timeout)
        resp.raise_for_status()
        return resp.json()

    def cancel_server_analyze(self) -> Dict[str, Any]:
        """停止服务端当前正在执行的照片分析任务。"""
        self.reload_config()
        url = f"{self._base_73e_url()}/analyze/cancel"
        timeout = max(float(self.cfg["http_timeout_sec"]), 10.0)
        resp = requests.post(url, json={}, timeout=timeout)
        resp.raise_for_status()
        return resp.json()

    def get_server_typography(self) -> Dict[str, Any]:
        """读取服务端当前文字/字体样式配置与可用中文字体清单。"""
        self.reload_config()
        url = f"{self._base_73e_url()}/typography"
        timeout = min(max(float(self.cfg["http_timeout_sec"]), 5.0), 10.0)
        resp = requests.get(url, timeout=timeout)
        resp.raise_for_status()
        return resp.json()

    def save_server_typography(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """保存文字/字体样式到服务端（可选立即重渲染当日图片）。"""
        self.reload_config()
        url = f"{self._base_73e_url()}/typography"
        timeout = max(float(self.cfg["http_timeout_sec"]), 60.0)
        resp = requests.post(url, json=payload, timeout=timeout)
        resp.raise_for_status()
        return resp.json()

    def fetch_server_typography_preview(self, params: Dict[str, str]) -> bytes:
        """向服务端请求实时 E6 底部文字栏像素预览 PNG。"""
        self.reload_config()
        url = f"{self._base_73e_url()}/typography/preview.png"
        timeout = min(max(float(self.cfg["http_timeout_sec"]), 5.0), 15.0)
        resp = requests.get(url, params=params, timeout=timeout)
        resp.raise_for_status()
        return resp.content

    def get_server_creative(self, with_weather: bool = False) -> Dict[str, Any]:
        """读取服务端当前艺术重绘与懂天气选片配置、缓存统计与最新天气状态。"""
        self.reload_config()
        url = f"{self._base_73e_url()}/creative"
        timeout = min(max(float(self.cfg["http_timeout_sec"]), 5.0), 12.0)
        params = {"with_weather": "1"} if with_weather else None
        resp = requests.get(url, params=params, timeout=timeout)
        resp.raise_for_status()
        return resp.json()

    def save_server_creative(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """保存艺术重绘与懂天气选片配置到服务端（可选立即重渲染当日图片）。"""
        self.reload_config()
        url = f"{self._base_73e_url()}/creative"
        timeout = max(float(self.cfg["http_timeout_sec"]), 90.0)
        resp = requests.post(url, json=payload, timeout=timeout)
        resp.raise_for_status()
        return resp.json()

    def fetch_server_creative_preview(self, params: Dict[str, str]) -> bytes:
        """向服务端请求实时 E6 艺术风格预览 PNG（使用当前照片或默认示意场景）。"""
        self.reload_config()
        url = f"{self._base_73e_url()}/creative/preview.png"
        timeout = min(max(float(self.cfg["http_timeout_sec"]), 8.0), 25.0)
        resp = requests.get(url, params=params, timeout=timeout)
        resp.raise_for_status()
        return resp.content

    def probe_server_weather(self, city: str, force: bool = True) -> Dict[str, Any]:
        """实时查询指定城市天气，用于 Web 面板「立即测天气」。"""
        self.reload_config()
        url = f"{self._base_73e_url()}/creative/weather"
        timeout = min(max(float(self.cfg["http_timeout_sec"]), 8.0), 15.0)
        resp = requests.get(
            url,
            params={"city": city, "force": "1" if force else "0"},
            timeout=timeout,
        )
        resp.raise_for_status()
        return resp.json()

    def random_painting(
        self,
        genre: Optional[str] = None,
        framing_mode: Optional[str] = None,
        painting_enhance: Optional[str] = None,
    ) -> Dict[str, Any]:
        """请求服务端从世界油画展挑选一幅未重复油画（按当前屏幕方向适配）并立即刷屏。"""
        with self._epd_lock():
            self.reload_config()
            state = load_state(self.state_path)
            orientation = self.cfg["orientation"]
            rotate_180 = bool(self.cfg["rotate_180"])
            recent_paintings = [str(x) for x in (state.get("recent_painting_ids") or []) if str(x)]

            try:
                url = f"{self._base_73e_url()}/paintings/random"
                payload: Dict[str, Any] = {
                    "exclude": recent_paintings,
                    "orientation": orientation,
                }
                if genre:
                    payload["genre"] = str(genre)
                if framing_mode:
                    payload["framing_mode"] = str(framing_mode)
                if painting_enhance:
                    payload["painting_enhance"] = str(painting_enhance)

                meta = self._http_post_json(url, payload)
                photo_id = str(meta.get("photo_id") or "")
                painting_id = str(meta.get("painting_id") or photo_id)

                raw_bin, source = self._fetch_random_bin_and_preview(orientation)
                eff_hash = self._effective_hash(raw_bin, rotate_180)
                now_str = dt.datetime.now().isoformat(timespec="seconds")

                logger.info(
                    "开始刷屏(世界油画展): orientation=%s, rotate_180=%s, painting=%s, title=%s, simulate=%s",
                    orientation,
                    rotate_180,
                    painting_id,
                    meta.get("title_zh", ""),
                    self.simulate,
                )
                with create_epd(simulate=self.simulate, mock_output_dir=self.cache_dir / "mock_epd") as epd:
                    epd.display_4bpp(raw_bin, rotate_180=rotate_180)

                new_recent = [x for x in recent_paintings if x != painting_id]
                if painting_id:
                    new_recent.append(painting_id)
                if len(new_recent) > 30:
                    new_recent = new_recent[-30:]

                photo_meta: Dict[str, Any] = {
                    "photo_id": photo_id,
                    "painting_id": painting_id,
                    "is_painting": True,
                    "liked": bool(meta.get("liked")),
                    "title_zh": meta.get("title_zh", ""),
                    "artist_zh": meta.get("artist_zh", ""),
                    "year": meta.get("year", ""),
                    "museum_zh": meta.get("museum_zh", ""),
                    "genre": meta.get("genre", ""),
                    "date": meta.get("date", ""),
                    "city": meta.get("city", ""),
                    "side": meta.get("side", ""),
                    "art": meta.get("art") or {},
                }
                state.update(
                    {
                        "last_mode": "random",
                        "last_photo_id": photo_id,
                        "recent_painting_ids": new_recent,
                        "last_orientation": orientation,
                        "last_rotate_180": rotate_180,
                        "last_displayed_hash": eff_hash,
                        "last_refresh_at": now_str,
                        "last_checked_at": now_str,
                        "last_source": source,
                        "last_photo_meta": photo_meta,
                        "last_preview_file": str(self._cache_random_png_path(orientation)),
                        "last_error": "",
                    }
                )
                save_state(self.state_path, state)
                return {
                    "refreshed": True,
                    "skipped_unchanged": False,
                    "mode": "painting",
                    "orientation": orientation,
                    "rotate_180": rotate_180,
                    "photo_id": photo_id,
                    "painting_id": painting_id,
                    "source": source,
                    "hash": eff_hash,
                    "photo": photo_meta,
                }
            except Exception as exc:
                state["last_error"] = str(exc)
                state["last_checked_at"] = dt.datetime.now().isoformat(timespec="seconds")
                save_state(self.state_path, state)
                raise

    def display_specific_painting(
        self,
        painting_id: str,
        framing_mode: Optional[str] = None,
        painting_enhance: Optional[str] = None,
    ) -> Dict[str, Any]:
        """请求服务端按指定 painting_id 渲染横/竖双方向产物并立即刷上墨水屏。"""
        with self._epd_lock():
            self.reload_config()
            state = load_state(self.state_path)
            orientation = self.cfg["orientation"]
            rotate_180 = bool(self.cfg["rotate_180"])
            try:
                url = f"{self._base_73e_url()}/paintings/display"
                payload: Dict[str, Any] = {"painting_id": str(painting_id)}
                if framing_mode:
                    payload["framing_mode"] = str(framing_mode)
                if painting_enhance:
                    payload["painting_enhance"] = str(painting_enhance)

                meta = self._http_post_json(url, payload)
                photo_id = str(meta.get("photo_id") or "")
                pid = str(meta.get("painting_id") or painting_id)

                raw_bin, source = self._fetch_random_bin_and_preview(orientation)
                eff_hash = self._effective_hash(raw_bin, rotate_180)
                now_str = dt.datetime.now().isoformat(timespec="seconds")

                with create_epd(simulate=self.simulate, mock_output_dir=self.cache_dir / "mock_epd") as epd:
                    epd.display_4bpp(raw_bin, rotate_180=rotate_180)

                photo_meta: Dict[str, Any] = {
                    "photo_id": photo_id,
                    "painting_id": pid,
                    "is_painting": True,
                    "liked": bool(meta.get("liked")),
                    "title_zh": meta.get("title_zh", ""),
                    "artist_zh": meta.get("artist_zh", ""),
                    "year": meta.get("year", ""),
                    "museum_zh": meta.get("museum_zh", ""),
                    "genre": meta.get("genre", ""),
                    "date": meta.get("date", ""),
                    "city": meta.get("city", ""),
                    "side": meta.get("side", ""),
                    "art": meta.get("art") or {},
                }
                state.update(
                    {
                        "last_mode": "random",
                        "last_photo_id": photo_id,
                        "last_orientation": orientation,
                        "last_rotate_180": rotate_180,
                        "last_displayed_hash": eff_hash,
                        "last_refresh_at": now_str,
                        "last_checked_at": now_str,
                        "last_source": source,
                        "last_photo_meta": photo_meta,
                        "last_preview_file": str(self._cache_random_png_path(orientation)),
                        "last_error": "",
                    }
                )
                save_state(self.state_path, state)
                return {
                    "refreshed": True,
                    "skipped_unchanged": False,
                    "mode": "painting",
                    "orientation": orientation,
                    "rotate_180": rotate_180,
                    "photo_id": photo_id,
                    "painting_id": pid,
                    "source": source,
                    "hash": eff_hash,
                    "photo": photo_meta,
                }
            except Exception as exc:
                state["last_error"] = str(exc)
                state["last_checked_at"] = dt.datetime.now().isoformat(timespec="seconds")
                save_state(self.state_path, state)
                raise

    def get_server_paintings_status(self) -> Dict[str, Any]:
        """读取服务端世界油画馆藏缓存状态。"""
        self.reload_config()
        url = f"{self._base_73e_url()}/paintings/status"
        timeout = min(max(float(self.cfg["http_timeout_sec"]), 5.0), 12.0)
        resp = requests.get(url, timeout=timeout)
        resp.raise_for_status()
        return resp.json()

    def list_server_paintings(self, filter_mode: str = "all", cached_only: bool = True) -> Dict[str, Any]:
        """读取服务端已缓存油画画廊列表（含喜欢状态与导览）。"""
        self.reload_config()
        url = f"{self._base_73e_url()}/paintings/list"
        timeout = min(max(float(self.cfg["http_timeout_sec"]), 5.0), 12.0)
        resp = requests.get(
            url,
            params={"filter": str(filter_mode), "cached_only": "1" if cached_only else "0"},
            timeout=timeout,
        )
        resp.raise_for_status()
        return resp.json()

    def fetch_server_painting_thumb(self, painting_id: str) -> bytes:
        """代理获取单幅油画的轻量 JPEG 缩略图。"""
        self.reload_config()
        url = f"{self._base_73e_url()}/paintings/thumb/{painting_id}.jpg"
        timeout = min(max(float(self.cfg["http_timeout_sec"]), 5.0), 15.0)
        resp = requests.get(url, timeout=timeout)
        resp.raise_for_status()
        return resp.content

    def like_server_painting(self, painting_id: str, liked: bool = True) -> Dict[str, Any]:
        """标记/取消喜欢某幅油画（同时同步更新本地 state 中的 liked 标记）。"""
        self.reload_config()
        url = f"{self._base_73e_url()}/paintings/like"
        timeout = min(max(float(self.cfg["http_timeout_sec"]), 5.0), 12.0)
        resp = requests.post(url, json={"painting_id": str(painting_id), "liked": bool(liked)}, timeout=timeout)
        resp.raise_for_status()
        res = resp.json()
        try:
            state = load_state(self.state_path)
            pm = state.get("last_photo_meta") or {}
            if pm.get("painting_id") == res.get("painting_id"):
                pm["liked"] = bool(res.get("liked"))
                state["last_photo_meta"] = pm
                save_state(self.state_path, state)
        except Exception:
            pass
        return res

    def dislike_server_painting(self, painting_id: str) -> Dict[str, Any]:
        """不喜欢某幅油画：请求服务端物理删除该画并永久屏蔽。"""
        self.reload_config()
        url = f"{self._base_73e_url()}/paintings/dislike"
        timeout = min(max(float(self.cfg["http_timeout_sec"]), 5.0), 12.0)
        resp = requests.post(url, json={"painting_id": str(painting_id)}, timeout=timeout)
        resp.raise_for_status()
        return resp.json()

    def search_server_paintings(self, query: str, limit: int = 3) -> Dict[str, Any]:
        """按油画名称或画家名（支持中文/英文）请求服务端检索并拉取公有领域油画。"""
        self.reload_config()
        url = f"{self._base_73e_url()}/paintings/search"
        timeout = max(float(self.cfg["http_timeout_sec"]), 60.0)
        resp = requests.post(url, json={"query": str(query), "limit": int(limit)}, timeout=timeout)
        resp.raise_for_status()
        return resp.json()

    def sync_server_paintings(
        self,
        limit: int = 8,
        genre: str = "all",
        discover_new: bool = False,
        force_discover: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """触发服务端从芝加哥/大都会博物馆拉取并缓存世界油画到本地。"""
        self.reload_config()
        url = f"{self._base_73e_url()}/paintings/sync"
        timeout = max(float(self.cfg["http_timeout_sec"]), 120.0)
        payload = {
            "limit": int(limit),
            "genre": str(genre),
            "discover_new": bool(discover_new),
            "force_discover": bool(discover_new if force_discover is None else force_discover),
        }
        resp = requests.post(url, json=payload, timeout=timeout)
        resp.raise_for_status()
        return resp.json()

    def fetch_server_painting_preview(self, params: Dict[str, str]) -> bytes:
        """向服务端请求实时世界油画 E6 装裱预览 PNG。"""
        self.reload_config()
        url = f"{self._base_73e_url()}/paintings/preview.png"
        timeout = min(max(float(self.cfg["http_timeout_sec"]), 10.0), 30.0)
        resp = requests.get(url, params=params, timeout=timeout)
        resp.raise_for_status()
        return resp.content



def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="InkTime RPi Zero PhotoPainter (7.3\" E6) 客户端")
    parser.add_argument(
        "-c",
        "--config",
        default=str(DEFAULT_CONFIG_PATH),
        help="配置文件路径（默认 rpi_photopainter/client_config.json）",
    )
    parser.add_argument(
        "--simulate",
        action="store_true",
        default=None,
        help="强制启用仿真模式（不访问树莓派 GPIO/SPI，输出仿真 PNG）",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="输出详细调试日志")

    sub = parser.add_subparsers(dest="command", required=True)

    p_ref = sub.add_parser("refresh", help="拉取并刷新今日照片")
    p_ref.add_argument("--index", type=int, default=None, help="指定今日照片索引 (0..N-1)")
    p_ref.add_argument("--force", action="store_true", help="忽略哈希去重强制刷屏")

    p_sched = sub.add_parser("scheduled-refresh", help="定时/开机刷屏入口（含低电保护、网络等待与策略分流）")
    p_sched.add_argument("--wait-network", type=int, default=None, help="等待服务端就绪秒数（默认读取配置）")

    sub.add_parser("next", help="切换到今日下一张候选照片并立即刷屏")
    sub.add_parser("random", help="从服务端全库随机抽一张未重复照片实时渲染并立即刷屏")

    p_tog = sub.add_parser("toggle-orientation", help="一键切换横屏/竖屏")
    p_tog.add_argument("--no-refresh", action="store_true", help="仅修改配置，暂不立即刷屏")

    p_set = sub.add_parser("set-orientation", help="设置横屏或竖屏")
    p_set.add_argument("orientation", choices=VALID_ORIENTATIONS)
    p_set.add_argument("--no-refresh", action="store_true", help="仅修改配置，暂不立即刷屏")

    p_rot = sub.add_parser("toggle-rotate180", help="一键切换 180° 倒置翻转")
    p_rot.add_argument("--no-refresh", action="store_true", help="仅修改配置，暂不立即刷屏")

    sub.add_parser("clear", help="清屏保养（刷白）")
    sub.add_parser("upload-logs", help="立即向服务端上报运行日志与硬件健康快照")
    sub.add_parser("status", help="输出当前配置与最近刷新状态 JSON")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    client = InkTimePhotoPainterClient(
        config_path=Path(args.config),
        simulate_override=True if args.simulate else None,
    )

    if args.command == "refresh":
        res = client.refresh(index=args.index, force=args.force)
    elif args.command == "scheduled-refresh":
        res = client.scheduled_refresh(wait_network_sec=args.wait_network)
    elif args.command == "next":
        res = client.next_photo()
    elif args.command == "random":
        res = client.random_photo()
    elif args.command == "toggle-orientation":
        res = client.toggle_orientation(refresh_now=not args.no_refresh)
    elif args.command == "set-orientation":
        res = client.set_orientation(args.orientation, refresh_now=not args.no_refresh)
    elif args.command == "toggle-rotate180":
        res = client.toggle_rotate_180(refresh_now=not args.no_refresh)
    elif args.command == "clear":
        res = client.clear_screen()
    elif args.command == "upload-logs":
        res = client.upload_diagnostics(event="manual")
    elif args.command == "status":
        res = client.get_status(include_server_stats=True)
    else:
        parser.error(f"未知命令: {args.command}")
        return 2

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
