from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from airrelay.ui.tray_policy import TrayManager


class _Host:
    def __init__(self, allowed: bool = True) -> None:
        self.allowed = allowed
        self.asked = 0
        self.status: str | None = None
        self.entered_no_tray = False
        self.left_no_tray = False
        self.shown = 0

    def ui(self, fn) -> None:
        fn()

    def after(self, delay_ms: int, fn) -> None:
        pass

    def closing(self) -> bool:
        return False

    def panel_hidden(self) -> bool:
        return True

    def show_panel(self) -> None:
        self.shown += 1

    def set_status(self, text: str) -> None:
        pass

    def enter_no_tray(self) -> None:
        self.entered_no_tray = True

    def leave_no_tray(self) -> None:
        self.left_no_tray = True

    def set_tray_status(self, text: str) -> None:
        self.status = text

    def ask_taskbar_permission(self) -> bool:
        self.asked += 1
        return self.allowed


def manager(host: _Host, *, tray_added: bool = True, settings=None) -> TrayManager:
    icon = SimpleNamespace(tray_added=tray_added, guid_text="{00000000-0000-0000-0000-000000000000}", _hwnd=1)
    return TrayManager(icon, host, settings={} if settings is None else settings, save=lambda: None)


class AuthorizationPromptTests(unittest.TestCase):
    def test_accepting_opens_the_taskbar_page_once(self) -> None:
        host = _Host(allowed=True)
        mgr = manager(host)
        with patch("airrelay.ui.tray_policy.open_taskbar_settings") as opener:
            mgr._ask_for_permission()
            self.assertEqual(host.asked, 1)
            opener.assert_called_once()
            self.assertTrue(mgr.settings["tray_prompted"])

            mgr._ask_for_permission()
        self.assertEqual(host.asked, 1)

    def test_dismissing_is_remembered_and_opens_nothing(self) -> None:
        host = _Host(allowed=False)
        mgr = manager(host)
        with patch("airrelay.ui.tray_policy.open_taskbar_settings") as opener:
            mgr._ask_for_permission()
        opener.assert_not_called()
        self.assertTrue(mgr.settings["tray_prompted"])


class TrayStatusTests(unittest.TestCase):
    def test_status_reports_where_the_icon_is(self) -> None:
        host = _Host()
        mgr = manager(host)

        with patch("airrelay.ui.tray_policy._ISOLATED_INSTANCE", False), patch(
            "airrelay.ui.tray_policy.tray_icon_is_visible", return_value=True
        ):
            mgr.refresh_status()
        self.assertEqual(host.status, "Taskbar")

        with patch("airrelay.ui.tray_policy._ISOLATED_INSTANCE", False), patch(
            "airrelay.ui.tray_policy.tray_icon_is_visible", return_value=False
        ):
            mgr.refresh_status()
        self.assertEqual(host.status, "Overflow")

        missing = manager(host, tray_added=False)
        with patch("airrelay.ui.tray_policy._ISOLATED_INSTANCE", False):
            missing.refresh_status()
        self.assertEqual(host.status, "Unavailable")


class NoTrayFallbackTests(unittest.TestCase):
    def test_entering_the_fallback_is_idempotent(self) -> None:
        host = _Host()
        mgr = manager(host)

        mgr.enter_no_tray()
        mgr.enter_no_tray()

        self.assertTrue(host.entered_no_tray)
        self.assertEqual(host.shown, 1)
        self.assertTrue(mgr.no_tray)

    def test_leaving_the_fallback_reports_back(self) -> None:
        host = _Host()
        mgr = manager(host)
        mgr.enter_no_tray()

        mgr.leave_no_tray()

        self.assertTrue(host.left_no_tray)
        self.assertFalse(mgr.no_tray)


if __name__ == "__main__":
    unittest.main()
