"""Application paths, constants, and durable settings."""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import shutil
import sys
from pathlib import Path
from typing import Any

APP_NAME = "AirRelay"
APP_VERSION = "1.0"

SAMPLE_WIDTH = 2
TARGET_RATE = 44100
TARGET_CHANNELS = 2
FRAME_BYTES = SAMPLE_WIDTH * TARGET_CHANNELS

MIN_LATENCY_MS = 92
DEFAULT_LATENCY_MS = 180
MAX_LATENCY_MS = 3000
LATENCY_PRESETS = {
    "Lowest": MIN_LATENCY_MS,
    "Default": DEFAULT_LATENCY_MS,
    "Balanced": 400,
    "Stable": 1000,
}

LOCAL_TARGET_MS = 30
LOCAL_MAX_MS = 120
LOCAL_JITTER_WAIT_MS = 8
LOCAL_CROSSFADE_FRAMES = 128
# How long the capture may stay empty before reads stop smoothing jitter and
# return silence immediately. Waiting 8 ms for an 8 ms packet while the PC is
# silent halves the stream rate, so the sender drifts behind the receiver.
LOCAL_STARVED_AFTER_S = 0.1

# A WASAPI loopback endpoint that delivers no callbacks at all is dead, not
# silent: silence still arrives as zeroed buffers. Reopening is the only
# recovery, but an idle PC stops delivering callbacks too, so reopening on a
# 2 s gap thrashed the device every few seconds. Wait long enough for an idle
# PC to be the boring explanation, and back off further from there; sleep and
# resume are rebuilt separately by _after_resume().
CAPTURE_STALL_S = 30.0
CAPTURE_STALL_MAX_WAIT_S = 60.0

# A paused video or an idle PC also stops loopback callbacks, so only complain
# after this long without a single captured buffer.
CAPTURE_INPUT_IDLE_S = 30.0

RESCAN_INTERVAL_MS = 30_000
RESCAN_EMPTY_MS = 5_000
# Nothing found is the normal state when the speaker is off, and a 5 s scan
# forever is a permanent mDNS query on the LAN. Back off instead.
RESCAN_EMPTY_STEPS_MS = (5_000, 15_000, 30_000, 60_000)

# A device that stops answering stays in the list for a while (a speaker that
# rebooted should keep its row and its switch state), then disappears.
DEVICE_STALE_S = 90.0

# The UI tick runs every 40 ms, so a gap this long means the process was
# suspended: sockets and the WASAPI endpoint are stale and must be rebuilt.
RESUME_GAP_S = 15.0

# Another AirPlay sender (iPhone, Mac) taking the speaker over ends our stream
# without packet loss. Reconnecting would start a takeover war, so step aside
# and wait for the user. A Wi-Fi dropout shows up as a retransmit burst first.
YIELD_MAX_RETRANSMITS = 10

# Bump when a stored field changes meaning or is dropped, and add the matching
# step to _migrate(). Without a version there is no way to tell an old file from
# a hand-edited one, so every change had to be guessed inside normalize_settings.
SETTINGS_VERSION = 2

DEFAULT_SETTINGS: dict[str, Any] = {
    "version": SETTINGS_VERSION,
    "latency_ms": DEFAULT_LATENCY_MS,
    "last_devices": [],
    "volumes": {},
    "appearance": "dark",
    "mute_local": True,
    "auto_reconnect": True,
    "auto_connect": True,
    "start_minimized": False,
    "manual_hosts": [],
    "tray_prompted": False,
}


def _base_env_dir(var: str, fallback: Path) -> Path:
    value = os.environ.get(var, "").strip()
    return Path(value) if value else fallback


def _override_dir() -> Path | None:
    """Portable escape hatch: AIRRELAY_DATA_DIR keeps data outside the profile."""
    value = os.environ.get("AIRRELAY_DATA_DIR", "").strip()
    return Path(value) if value else None


def app_dir() -> Path:
    """Folder holding settings.json and pyatv credentials.

    An installed build keeps them in ``%APPDATA%\\AirRelay`` so the program
    folder (Program Files) only ever holds read-only binaries. Running from
    source keeps them at the project root: one level above the package, or two
    when the package sits in a ``src`` directory.
    """
    if getattr(sys, "frozen", False):
        override = _override_dir()
        if override is not None:
            return override
        return _base_env_dir("APPDATA", Path.home() / "AppData" / "Roaming") / APP_NAME
    root = Path(__file__).resolve().parent.parent
    return root.parent if root.name.lower() == "src" else root


def log_dir() -> Path:
    """Folder for the rotating log and the tray .ico scratch files.

    Logs and other disposable state belong in LOCALAPPDATA, not in the roaming
    profile, so they never follow a roaming user between machines.
    """
    override = _override_dir()
    if getattr(sys, "frozen", False):
        base = override if override is not None else _base_env_dir(
            "LOCALAPPDATA", Path.home() / "AppData" / "Local"
        ) / APP_NAME
        return base / "logs"
    return app_dir() / "logs"


SETTINGS_PATH = app_dir() / "settings.json"


def _int_in_range(value: Any, default: int, low: int, high: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(low, min(high, parsed))


def _bool(value: Any, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _unique_strings(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value).strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def is_ipv4(value: str) -> bool:
    try:
        ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError:
        return False
    return True


def _migrate(raw: dict[str, Any]) -> dict[str, Any]:
    """Bring a stored settings dictionary up to SETTINGS_VERSION."""
    data = dict(raw)
    version = data.get("version")
    if not isinstance(version, int) or version < 2:
        # v1 kept a single global "volume"; per-device volumes replaced it.
        data.pop("volume", None)
    data["version"] = SETTINGS_VERSION
    return data


def normalize_settings(raw: Any) -> dict[str, Any]:
    """Return a forward-compatible, validated settings dictionary."""
    data = dict(DEFAULT_SETTINGS)
    if isinstance(raw, dict):
        data.update(_migrate(raw))
    data["version"] = SETTINGS_VERSION

    data["latency_ms"] = _int_in_range(
        data.get("latency_ms"), DEFAULT_LATENCY_MS, MIN_LATENCY_MS, MAX_LATENCY_MS
    )
    data["last_devices"] = _unique_strings(data.get("last_devices"))
    data["manual_hosts"] = [host for host in _unique_strings(data.get("manual_hosts")) if is_ipv4(host)]
    appearance = data.get("appearance")
    data["appearance"] = appearance if appearance in {"dark", "light", "system"} else "dark"
    for key in (
        "mute_local",
        "auto_reconnect",
        "auto_connect",
        "start_minimized",
        "tray_prompted",
    ):
        data[key] = _bool(data.get(key), bool(DEFAULT_SETTINGS[key]))

    volumes: dict[str, int] = {}
    source_volumes = data.get("volumes")
    if isinstance(source_volumes, dict):
        for key, value in source_volumes.items():
            if str(key):
                volumes[str(key)] = _int_in_range(value, 50, 0, 100)
    data["volumes"] = volumes
    return data


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def load_settings(path: Path | None = None) -> dict[str, Any]:
    """Load settings, falling back to the last good backup if needed."""
    target = SETTINGS_PATH if path is None else path
    candidates = (target, target.with_suffix(target.suffix + ".bak"))
    for candidate in candidates:
        try:
            return normalize_settings(_read_json(candidate))
        except FileNotFoundError:
            continue
        except Exception as exc:
            logging.warning("could not load settings from %s: %s", candidate, exc)
    return normalize_settings({})


def save_settings(data: dict[str, Any], path: Path | None = None) -> bool:
    """Atomically save settings and retain the previous file as a backup."""
    target = SETTINGS_PATH if path is None else path
    normalized = normalize_settings(data)
    temp = target.with_suffix(target.suffix + ".tmp")
    backup = target.with_suffix(target.suffix + ".bak")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            try:
                _read_json(target)
            except Exception:
                # Keep the last known-good backup instead of replacing it with
                # the corrupt primary file during recovery.
                logging.warning("not backing up unreadable settings file")
            else:
                shutil.copy2(target, backup)
        temp.write_text(
            json.dumps(normalized, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temp, target)
        return True
    except Exception:
        logging.exception("save settings")
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        return False
