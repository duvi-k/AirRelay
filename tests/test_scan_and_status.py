"""Discovery lifecycle and the status line.

The device list used to only ever grow, an empty scan ran every 5 s forever,
and the reason a connection was retrying never reached the UI.
"""

from __future__ import annotations

import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from airrelay.config import DEVICE_STALE_S, RESCAN_EMPTY_STEPS_MS
from airrelay.session import Receiver
from main import AirRelayApp


def _receiver(identifier: str, *, want: bool = False, age: float = 0.0) -> Receiver:
    return Receiver(
        identifier=identifier,
        conf=None,
        name=identifier,
        address="192.168.1.10",
        want=want,
        last_seen=time.monotonic() - age,
    )


def _app(receivers: dict[str, Receiver]):
    app = AirRelayApp.__new__(AirRelayApp)
    app.receivers = receivers
    app.settings = {}
    app._scanning = True
    app._closing = False
    app._pending_auto_connect = set()
    app._empty_scans = 0
    app.auto_connect = SimpleNamespace(get=lambda: False)
    app.view = SimpleNamespace(
        refresh_btn=SimpleNamespace(configure=lambda **kwargs: None),
        add_row=Mock(),
        remove_row=Mock(),
        render=Mock(),
        show_empty=Mock(),
    )
    app._update_global_state = Mock()
    scheduled: list[int] = []
    app.root = SimpleNamespace(after=lambda delay, _fn: scheduled.append(delay))
    return app, scheduled


def _empty_scan():
    return SimpleNamespace(result=lambda: [])


class DevicePruningTests(unittest.TestCase):
    def test_a_device_that_left_the_network_loses_its_row(self) -> None:
        stale = _receiver("mac:AA", age=DEVICE_STALE_S + 10)
        app, _ = _app({"mac:AA": stale})

        app._scan_done(_empty_scan())

        self.assertNotIn("mac:AA", app.receivers)
        app.view.remove_row.assert_called_once_with(stale)
        app.view.show_empty.assert_called_once()

    def test_a_device_that_is_still_connecting_is_kept(self) -> None:
        connecting = _receiver("mac:BB", want=True, age=DEVICE_STALE_S + 10)
        app, _ = _app({"mac:BB": connecting})

        app._scan_done(_empty_scan())

        self.assertIn("mac:BB", app.receivers)
        app.view.remove_row.assert_not_called()

    def test_a_recently_seen_device_is_not_dropped_yet(self) -> None:
        fresh = _receiver("mac:CC", age=1.0)
        app, _ = _app({"mac:CC": fresh})

        app._scan_done(_empty_scan())

        self.assertIn("mac:CC", app.receivers)


class ScanBackoffTests(unittest.TestCase):
    def test_an_empty_scan_backs_off_instead_of_polling_every_five_seconds(self) -> None:
        app, scheduled = _app({})

        for _ in RESCAN_EMPTY_STEPS_MS:
            app._scan_done(_empty_scan())

        self.assertEqual(scheduled[0], RESCAN_EMPTY_STEPS_MS[0])
        self.assertEqual(scheduled[-1], RESCAN_EMPTY_STEPS_MS[-1])
        self.assertEqual(scheduled, list(RESCAN_EMPTY_STEPS_MS))


class StartupAutoConnectTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app, _ = _app({})
        self.app.settings["last_devices"] = ["kitchen", "office"]
        self.app._pending_auto_connect = set(self.app.settings["last_devices"])
        self.app.auto_connect = SimpleNamespace(get=lambda: True)
        self.app._save_soon = Mock()
        self.app._set_state = Mock()
        self.app._stop_stream = Mock()
        self.app.sessions = Mock()
        self.app.worker = Mock()

    def scan(self, *names: str) -> None:
        configs = [
            SimpleNamespace(identifier=name, name=name, address="192.168.1.20", get_service=lambda _: None)
            for name in names
        ]
        self.app._scan_done(SimpleNamespace(result=lambda: configs))

    def test_remembered_speakers_can_appear_on_different_scans(self) -> None:
        self.scan()
        self.scan("other")
        self.scan("kitchen")
        self.assertTrue(self.app.receivers["id:kitchen"].want)
        self.assertCountEqual(self.app.settings["last_devices"], ["kitchen", "office"])
        self.app.disconnect(self.app.receivers["id:kitchen"])
        self.scan("kitchen", "office")
        self.scan("kitchen", "office")
        self.assertTrue(self.app.receivers["id:office"].want)
        self.assertFalse(self.app.receivers["id:kitchen"].want)
        self.assertFalse(self.app.receivers["id:other"].want)
        self.assertEqual(self.app.settings["last_devices"], ["office"])
        self.assertEqual(self.app.worker.submit.call_count, 2)

    def test_disconnect_all_cancels_undiscovered_speakers(self) -> None:
        self.scan("kitchen")
        self.app.disconnect_all()
        self.scan("kitchen", "office")
        self.assertFalse(any(r.want for r in self.app.receivers.values()))
        self.assertEqual(self.app.settings["last_devices"], [])


class StatusLineTests(unittest.TestCase):
    @staticmethod
    def _status_app(receiver: Receiver) -> AirRelayApp:
        app = AirRelayApp.__new__(AirRelayApp)
        app.receivers = {receiver.identifier: receiver}
        app.view = SimpleNamespace(
            scope=SimpleNamespace(set_content=Mock()),
            status=SimpleNamespace(configure=Mock()),
        )
        app.mute_local = SimpleNamespace(get=lambda: False)
        app.local_mute = SimpleNamespace(restore=Mock(), sync=Mock())
        app.hub = SimpleNamespace(virtual_device=False)
        app.latency_ms = SimpleNamespace(get=lambda: 180)
        app.tray = SimpleNamespace(set_state=Mock(), title="")
        app._scanning = False
        app._no_input = False
        app._tray_live = False
        app._source_warned = False
        return app

    def test_the_retry_reason_reaches_the_status_line(self) -> None:
        receiver = _receiver("mac:DD", want=True)
        receiver.state = "reconnecting"
        receiver.detail = "Device not responding, retrying in 8s"
        app = self._status_app(receiver)

        with patch("main.place_tray_icon_before_system", return_value=True):
            app._update_global_state()

        text = app.view.status.configure.call_args.kwargs["text"]
        self.assertIn("RETRY", text)
        self.assertIn("retrying in 8s", text)

    def test_two_devices_keep_the_generic_text(self) -> None:
        first = _receiver("mac:EE", want=True)
        first.state = "reconnecting"
        first.detail = "first detail"
        second = _receiver("mac:FF", want=True)
        second.state = "reconnecting"
        second.detail = "second detail"
        app = self._status_app(first)
        app.receivers[second.identifier] = second

        with patch("main.place_tray_icon_before_system", return_value=True):
            app._update_global_state()

        text = app.view.status.configure.call_args.kwargs["text"]
        self.assertNotIn("first detail", text)
        self.assertNotIn("second detail", text)


class ResumeTests(unittest.TestCase):
    def test_a_resume_with_nothing_live_does_nothing(self) -> None:
        app = AirRelayApp.__new__(AirRelayApp)
        app.receivers = {}
        app.hub = SimpleNamespace(running=False, restart_capture=Mock())
        app._no_input = False
        app._silent_warned = False

        app._after_resume(30.0)

        app.hub.restart_capture.assert_not_called()


if __name__ == "__main__":
    unittest.main()
