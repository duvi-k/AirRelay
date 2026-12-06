from __future__ import annotations

import asyncio
import contextlib
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from airrelay.pairing import PairingFlow
from airrelay.session import Receiver, low_latency_failed, receiver_took_over
from airrelay.sessions import SessionRunner
from main import AirRelayApp


class ConnectionStateTests(unittest.TestCase):
    @staticmethod
    def _receiver(epoch: int = 3) -> Receiver:
        return Receiver(
            identifier="mac:AABBCCDDEEFF",
            conf=None,
            name="Living Room",
            address="192.168.1.20",
            want=True,
            auth_pending=True,
            epoch=epoch,
        )

    def test_auth_ticket_must_match_generation(self) -> None:
        receiver = self._receiver()
        self.assertTrue(PairingFlow.auth_is_current(receiver, 3))
        self.assertFalse(PairingFlow.auth_is_current(receiver, 2))

        receiver.auth_pending = False
        self.assertFalse(PairingFlow.auth_is_current(receiver, 3))

    def test_end_session_disables_only_its_own_generation(self) -> None:
        app = AirRelayApp.__new__(AirRelayApp)
        app._remember = Mock()
        app._set_state = Mock()

        stale = self._receiver(epoch=3)
        app._end_session(stale, 2, "idle")
        self.assertTrue(stale.want)
        self.assertEqual(stale.epoch, 3)

        current = self._receiver(epoch=4)
        app._end_session(current, 4, "error", "PIN rejected")
        self.assertFalse(current.want)
        self.assertFalse(current.auth_pending)
        self.assertEqual(current.epoch, 5)
        app._set_state.assert_called_once_with(current, "error", "PIN rejected")

    def test_disconnect_immediately_clears_live_state(self) -> None:
        app = AirRelayApp.__new__(AirRelayApp)
        app._remember = Mock()
        app._stop_stream = Mock()
        app._set_state = Mock()
        receiver = self._receiver(epoch=6)
        receiver.state = "streaming"

        app.disconnect(receiver)

        self.assertFalse(receiver.want)
        self.assertFalse(receiver.auth_pending)
        self.assertEqual(receiver.epoch, 7)
        app._stop_stream.assert_called_once_with(receiver)
        app._set_state.assert_called_once_with(receiver, "idle")

    def test_low_latency_failure_is_detected(self) -> None:
        self.assertTrue(low_latency_failed(92, 5.0))
        self.assertFalse(low_latency_failed(180, 5.0))
        self.assertFalse(low_latency_failed(92, 30.0))

    def test_another_sender_taking_over_is_detected(self) -> None:
        # Receiver ended a live session with no packet loss: another sender.
        self.assertTrue(receiver_took_over(30.0, 0, True))
        self.assertTrue(receiver_took_over(30.0, 6, True))

    def test_wifi_dropout_and_own_stops_do_not_yield(self) -> None:
        # A loss burst means the link died; we must reconnect.
        self.assertFalse(receiver_took_over(30.0, 38, True))
        # Our own stop (fade/latency change/shutdown) is not a takeover.
        self.assertFalse(receiver_took_over(30.0, 0, False))
        # A session that barely started is a setup problem, not a takeover.
        self.assertFalse(receiver_took_over(1.0, 0, True))

    def test_latency_change_applies_immediately_with_fade(self) -> None:
        app = AirRelayApp.__new__(AirRelayApp)
        app._latency_job = None
        app.latency_ms = SimpleNamespace(get=lambda: 400)
        receiver = self._receiver(epoch=3)
        receiver.state = "streaming"
        receiver.detail = "180 ms"
        app.receivers = {receiver.identifier: receiver}
        app._stop_stream = Mock()
        app.set_status = Mock()

        app._apply_latency()
        self.assertTrue(receiver.restart)
        self.assertTrue(receiver.fade_in)
        app._stop_stream.assert_called_once_with(receiver, fade_ms=160)


class StreamWatchdogTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def _runner():
        ctx = SimpleNamespace(
            ui=lambda fn: fn(),
            _set_state_for=Mock(),
            _is_current=lambda r, epoch: r.want and r.epoch == epoch,
        )
        return SessionRunner(ctx), ctx

    async def test_dead_receiver_is_reported_before_the_stream_ends(self) -> None:
        runner, ctx = self._runner()
        receiver = SimpleNamespace(name="Living Room", want=True, epoch=2)
        stream_task = asyncio.create_task(asyncio.sleep(30))
        try:
            with patch("airrelay.sessions.raop_link_dead", return_value=True), patch(
                "airrelay.sessions.LINK_CHECK_INTERVAL_S", 0.01
            ):
                await asyncio.wait_for(
                    runner._watch(receiver, 2, object(), stream_task), 1
                )
        finally:
            stream_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await stream_task

        ctx._set_state_for.assert_called_once()
        self.assertEqual(ctx._set_state_for.call_args.args[2], "reconnecting")

    async def test_stalled_stream_is_reported_even_when_rtsp_is_alive(self) -> None:
        runner, ctx = self._runner()
        receiver = SimpleNamespace(name="Living Room", want=True, epoch=2)
        stream_task = asyncio.create_task(asyncio.sleep(30))
        try:
            with patch("airrelay.sessions.raop_link_dead", return_value=False), patch(
                "airrelay.sessions.raop_stream_position", return_value=5.0
            ), patch("airrelay.sessions.LINK_CHECK_INTERVAL_S", 0.01), patch(
                "airrelay.sessions.LINK_START_GRACE_S", 0.0
            ), patch("airrelay.sessions.LINK_STALL_S", 0.0):
                await asyncio.wait_for(
                    runner._watch(receiver, 2, object(), stream_task), 1
                )
        finally:
            stream_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await stream_task

        ctx._set_state_for.assert_called_once()
        self.assertIn("lagging", ctx._set_state_for.call_args.args[3])


class VolumeSenderTests(unittest.IsolatedAsyncioTestCase):
    async def test_pending_write_stays_on_its_original_connection(self) -> None:
        app = AirRelayApp.__new__(AirRelayApp)
        old, new = object(), object()
        receiver = Receiver("speaker", None, "Speaker", "", want=True, state="streaming", atv=old)

        async def switch_connection(_atv, _value):
            receiver.atv = new
            receiver.volume = 25

        with patch("main.raop_set_volume", side_effect=switch_connection) as write:
            app._kick_volume(receiver)
            await receiver.volume_task
            write.assert_awaited_once_with(old, 50)


if __name__ == "__main__":
    unittest.main()
