from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from airrelay import config
from airrelay.config import (
    DEFAULT_LATENCY_MS,
    MAX_LATENCY_MS,
    MIN_LATENCY_MS,
    SETTINGS_VERSION,
    app_dir,
    load_settings,
    normalize_settings,
    save_settings,
)


class SettingsTests(unittest.TestCase):
    def test_normalizes_invalid_values(self) -> None:
        settings = normalize_settings(
            {
                "latency_ms": -1,
                "last_devices": ["a", "a", "", 3],
                "manual_hosts": "bad",
                "volumes": {"speaker": 150, "bad": "x"},
                "appearance": "purple",
                "mute_local": "yes",
                "start_minimized": True,
            }
        )

        self.assertEqual(settings["latency_ms"], MIN_LATENCY_MS)
        self.assertEqual(settings["last_devices"], ["a", "3"])
        self.assertEqual(settings["manual_hosts"], [])
        self.assertEqual(settings["volumes"], {"speaker": 100, "bad": 50})
        self.assertEqual(settings["appearance"], "dark")
        self.assertTrue(settings["mute_local"])
        self.assertTrue(settings["start_minimized"])

    def test_default_latency_is_recommended_balanced_value(self) -> None:
        self.assertEqual(normalize_settings({})["latency_ms"], DEFAULT_LATENCY_MS)
        self.assertGreaterEqual(DEFAULT_LATENCY_MS, MIN_LATENCY_MS)
        self.assertLessEqual(DEFAULT_LATENCY_MS, MAX_LATENCY_MS)

    def test_old_ipv6_entry_does_not_break_manual_ipv4_discovery(self) -> None:
        saved = {"manual_hosts": ["fe80::1", "192.168.1.15"]}
        self.assertEqual(normalize_settings(saved)["manual_hosts"], ["192.168.1.15"])

    def test_atomic_save_and_backup_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            first = normalize_settings({"latency_ms": 180, "volume": 40})
            second = normalize_settings({"latency_ms": 240, "volume": 55})

            self.assertTrue(save_settings(first, path))
            self.assertTrue(save_settings(second, path))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["latency_ms"], 240)

            path.write_text("{broken", encoding="utf-8")
            recovered = load_settings(path)
            self.assertEqual(recovered["latency_ms"], 180)
            self.assertFalse(path.with_suffix(".json.tmp").exists())

            repaired = normalize_settings({"latency_ms": 260, "volume": 44})
            self.assertTrue(save_settings(repaired, path))
            self.assertEqual(
                json.loads(path.with_suffix(".json.bak").read_text(encoding="utf-8"))[
                    "latency_ms"
                ],
                180,
            )
            self.assertEqual(load_settings(path)["latency_ms"], 260)

    def test_app_dir_is_project_root_not_src(self) -> None:
        root = app_dir()
        self.assertNotEqual(root.name.lower(), "src")
        self.assertTrue((root / "packaging" / "AirRelay.spec").is_file())

    def test_source_run_keeps_logs_under_the_project(self) -> None:
        self.assertEqual(config.log_dir(), app_dir() / "logs")


class InstallLocationTests(unittest.TestCase):
    """An installed build is not portable: binaries and data live apart."""

    ROAMING = r"C:\Users\me\AppData\Roaming"
    LOCAL = r"C:\Users\me\AppData\Local"

    def _frozen(self):
        return mock.patch.object(config.sys, "frozen", True, create=True)

    def test_installed_build_separates_data_from_program_files(self) -> None:
        env = {"APPDATA": self.ROAMING, "LOCALAPPDATA": self.LOCAL}
        with self._frozen(), mock.patch.dict(os.environ, env):
            os.environ.pop("AIRRELAY_DATA_DIR", None)
            self.assertEqual(config.app_dir(), Path(self.ROAMING) / "AirRelay")
            self.assertEqual(
                config.log_dir(), Path(self.LOCAL) / "AirRelay" / "logs"
            )
            self.assertNotIn("Program Files", str(config.app_dir()))

    def test_data_dir_override_keeps_a_portable_copy(self) -> None:
        env = {
            "APPDATA": self.ROAMING,
            "LOCALAPPDATA": self.LOCAL,
            "AIRRELAY_DATA_DIR": r"D:\Tools\AirRelay",
        }
        with self._frozen(), mock.patch.dict(os.environ, env):
            self.assertEqual(config.app_dir(), Path(r"D:\Tools\AirRelay"))
            self.assertEqual(config.log_dir(), Path(r"D:\Tools\AirRelay") / "logs")


class SettingsMigrationTests(unittest.TestCase):
    def test_v1_file_loses_the_global_volume_key(self) -> None:
        # v1 kept one global "volume"; per-device volumes replaced it.
        settings = normalize_settings({"version": 1, "volume": 42, "latency_ms": 400})
        self.assertEqual(settings["version"], SETTINGS_VERSION)
        self.assertNotIn("volume", settings)
        self.assertEqual(settings["latency_ms"], 400)

    def test_file_without_a_version_is_treated_as_v1(self) -> None:
        settings = normalize_settings({"volume": 10})
        self.assertEqual(settings["version"], SETTINGS_VERSION)
        self.assertNotIn("volume", settings)


if __name__ == "__main__":
    unittest.main()
