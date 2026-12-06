"""Contracts that keep the UI wiring from silently rotting.

1.2.3 shipped with ``RetroDialog`` unable to read a single attribute from the
application object: every dialog raised ``AttributeError``, the UI queue
swallowed it, and the only visible effect was that About, +IP and every pairing
prompt did nothing. These tests pin the surface instead of the behaviour, so a
lost forwarding block fails here rather than in the field.
"""

from __future__ import annotations

import ctypes
import unittest
from ctypes import wintypes
from types import SimpleNamespace
from unittest.mock import Mock, patch

from airrelay.ui import settings_window
from main import AirRelayApp


class DialogSurfaceTests(unittest.TestCase):
    def test_application_exposes_what_retro_dialog_reads(self) -> None:
        # Keep in sync with airrelay.widgets.RetroDialog.__init__.
        for name in ("panel", "settings_win", "ico_path", "label", "text_button"):
            self.assertTrue(hasattr(AirRelayApp, name), name)

    def test_application_satisfies_the_pairing_host(self) -> None:
        # Keep in sync with airrelay.pairing.PairingHost.
        for name in (
            "_show_window",
            "_is_current",
            "_set_state_for",
            "_end_session",
            "_start_session",
        ):
            self.assertTrue(hasattr(AirRelayApp, name), name)

    def test_panel_handle_helper_exists(self) -> None:
        # Used by _suspend_paint; without it the theme switch only logs debug.
        self.assertTrue(hasattr(AirRelayApp, "_panel_hwnd"))


class SettingsFrameTests(unittest.TestCase):
    def test_drag_keeps_outer_size_without_intercepting_resize_or_frame_changes(self) -> None:
        bounds = wintypes.RECT(-900, 40, -262, 454)

        def get_rect(_hwnd, output):
            ctypes.memmove(output, ctypes.byref(bounds), ctypes.sizeof(bounds))
            return 1

        with (
            patch.object(settings_window.ctypes.windll.user32, "GetWindowRect", side_effect=get_rect),
            patch.object(settings_window._controls, "DefSubclassProc", return_value=0),
        ):
            for width, height, flags, expected in (
                (638, 414, 0x0214, 0x0215),  # native move: add SWP_NOSIZE
                (638, 450, 0x0214, 0x0214),  # vertical resize
                (640, 414, 0x0214, 0x0214),  # new width
                (638, 414, 0x0034, 0x0034),  # recalculate non-client frame
            ):
                with self.subTest(width=width, height=height, flags=flags):
                    pos = settings_window._WindowPos(cx=width, cy=height, flags=flags)
                    settings_window._settings_frame(1, 0x0046, 0, ctypes.addressof(pos), 1, 0)
                    self.assertEqual(pos.flags, expected)

    def test_activation_and_frame_damage_do_not_paint_over_the_title(self) -> None:
        with (
            patch.object(settings_window.ctypes.windll.user32, "IsIconic", return_value=False),
            patch.object(settings_window._controls, "DefSubclassProc", return_value=1) as default_proc,
        ):
            self.assertEqual(settings_window._settings_frame(1, 0x0085, 1, 0, 1, 0), 0)
            default_proc.assert_not_called()
            for active in (0, 1):
                self.assertEqual(settings_window._settings_frame(1, 0x0086, active, 0, 1, 0), 1)
                default_proc.assert_called_with(1, 0x0086, active, -1)


class TickTests(unittest.TestCase):
    def test_a_failing_tick_still_schedules_the_next_one(self) -> None:
        app = AirRelayApp.__new__(AirRelayApp)
        app._closing = False
        app._tick_once = Mock(side_effect=RuntimeError("boom"))
        scheduled: list[int] = []
        app.root = SimpleNamespace(after=lambda delay, _fn: scheduled.append(delay))

        with self.assertLogs(level="ERROR"):
            app._tick()

        self.assertEqual(scheduled, [40])

    def test_a_tick_does_not_reschedule_while_closing(self) -> None:
        app = AirRelayApp.__new__(AirRelayApp)
        app._closing = True
        app.root = SimpleNamespace(after=Mock())

        app._tick()

        app.root.after.assert_not_called()


if __name__ == "__main__":
    unittest.main()
