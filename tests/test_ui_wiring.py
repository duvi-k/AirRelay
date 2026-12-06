"""Contracts that keep the UI wiring from silently rotting.

1.2.3 shipped with ``RetroDialog`` unable to read a single attribute from the
application object: every dialog raised ``AttributeError``, the UI queue
swallowed it, and the only visible effect was that About, +IP and every pairing
prompt did nothing. These tests pin the surface instead of the behaviour, so a
lost forwarding block fails here rather than in the field.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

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
