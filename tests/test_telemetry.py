#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import tempfile
import unittest
from pathlib import Path

from device_telemetry_store import DeviceTelemetryStore
from rpi_photopainter.hardware.telemetry import _redact_lines
from rpi_photopainter.hardware.ups_ina219 import UPSProtectionGuard, UPSReading


class TestDeviceTelemetry(unittest.TestCase):
    def test_redact_lines_masks_secrets(self) -> None:
        lines = [
            "GET http://192.168.1.109:8765/static/inktime/secret_key_999/73e/meta.json",
            "normal log line without secret",
        ]
        cleaned = _redact_lines(lines, ["secret_key_999"])
        self.assertNotIn("secret_key_999", cleaned[0])
        self.assertIn("***", cleaned[0])
        self.assertEqual(cleaned[1], "normal log line without secret")

    def test_telemetry_store_history_cap_and_shutdown_state(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = DeviceTelemetryStore(Path(td), max_history=10)
            for i in range(15):
                store.save_report(
                    {
                        "event": "heartbeat",
                        "hostname": "inktime",
                        "ups": {"available": True, "percent": 80.0 - i, "bus_voltage_v": 4.0, "current_ma": -200.0},
                        "system": {"wifi_signal_dbm": -55, "cpu_temp_c": 45.0},
                        "logs": {"journal": [f"line {i}"], "kernel": []},
                    },
                    remote_ip="192.168.1.195",
                )
            snap = store.get_latest_and_history(limit=50)
            self.assertTrue(snap["has_report"])
            self.assertTrue(snap["online"])
            self.assertEqual(len(snap["history"]), 10)
            self.assertEqual(snap["latest"]["logs"]["journal"], ["line 14"])

            # 模拟低电量关机前最后一次上报，应立刻将 online 置为 False
            store.save_report(
                {
                    "event": "low_battery_shutdown",
                    "hostname": "inktime",
                    "ups": {"available": True, "percent": 13.5, "bus_voltage_v": 3.41, "current_ma": -240.0},
                    "system": {"under_voltage_occurred": True},
                    "logs": {"journal": ["即将执行安全关机"], "kernel": []},
                },
                remote_ip="192.168.1.195",
            )
            snap2 = store.get_latest_and_history(limit=50)
            self.assertFalse(snap2["online"])
            self.assertEqual(snap2["latest"]["event"], "low_battery_shutdown")

    def test_ups_guard_runs_pre_shutdown_before_shutdown(self) -> None:
        events: list[str] = []
        guard = UPSProtectionGuard(
            low_battery_percent=15.0,
            low_voltage_v=3.45,
            consecutive_checks=2,
            auto_shutdown=True,
            pre_shutdown_fn=lambda: events.append("pre_shutdown_upload"),
            shutdown_fn=lambda: events.append("shutdown"),
        )
        low = UPSReading(
            available=True,
            bus_voltage_v=3.40,
            shunt_voltage_mv=-22.0,
            current_ma=-220.0,
            power_w=0.75,
            percent=12.0,
            is_charging=False,
            power_state="discharging",
        )
        guard.evaluate(low)
        self.assertEqual(events, [])
        res = guard.evaluate(low)
        self.assertTrue(res["shutdown_triggered"])
        self.assertEqual(events, ["pre_shutdown_upload", "shutdown"])

    def test_scheduled_refresh_reports_error_on_exception(self) -> None:
        from unittest import mock

        from rpi_photopainter.config_store import save_client_config
        from rpi_photopainter.inktime_client import InkTimePhotoPainterClient

        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "client_config.json"
            save_client_config(
                {
                    "server_url": "http://127.0.0.1:8765",
                    "download_key": "testkey",
                    "boot_network_wait_sec": 0,
                    "telemetry_enabled": True,
                    "low_battery_skip_refresh": False,
                    "simulate": True,
                },
                cfg_path,
            )
            client = InkTimePhotoPainterClient(config_path=cfg_path, simulate_override=True)
            reported = []
            with mock.patch.object(client, "refresh", side_effect=RuntimeError("GPIO busy")), mock.patch.object(
                client,
                "upload_diagnostics",
                side_effect=lambda **kw: reported.append(kw),
            ):
                with self.assertRaisesRegex(RuntimeError, "GPIO busy"):
                    client.scheduled_refresh(wait_network_sec=0)

            self.assertEqual(len(reported), 1)
            self.assertEqual(reported[0]["event"], "scheduled_refresh_error")
            self.assertIn("GPIO busy", reported[0]["extra"]["error"])


if __name__ == "__main__":
    unittest.main()
