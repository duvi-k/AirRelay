from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from airrelay.session import Receiver
from airrelay.sessions import SessionRunner


class _FakeHub:
    """Records subscription so the runner's teardown can be asserted."""

    input_overflows = 0

    def __init__(self) -> None:
        self.sources: list[object] = []

    def subscribe(self, source) -> None:
        self.sources.append(source)

    def unsubscribe(self, source) -> None:
        pass


class _FakeStream:
    async def stream_file(self, source) -> None:
        """A receiver that ends the session by itself."""


class _FakeAtv:
    stream = _FakeStream()


def make_ctx(*, auto_reconnect: bool = True):
    ctx = SimpleNamespace(
        hub=_FakeHub(),
        latency_ms=SimpleNamespace(get=lambda: 180),
        worker=SimpleNamespace(loop=asyncio.get_running_loop()),
        auto_reconnect=SimpleNamespace(get=lambda: auto_reconnect),
        tray=SimpleNamespace(notify=Mock()),
        ui=lambda fn: fn(),
        _set_state_for=Mock(),
        _end_session=Mock(),
        _remember=Mock(),
        _note_low_latency_failure=Mock(return_value=None),
        _set_latency=Mock(),
        _adopt_volume=Mock(),
        _kick_volume=Mock(),
        _stop_stream=Mock(),
        set_status=Mock(),
        pairing=SimpleNamespace(storage=AsyncMock(return_value=object())),
    )
    ctx._is_current = lambda receiver, epoch: receiver.want and receiver.epoch == epoch
    return ctx


def make_receiver() -> Receiver:
    return Receiver(
        identifier="aa:bb", conf=object(), name="Speaker", address="192.168.1.9",
        want=True, epoch=1,
    )


def connected_receiver(position=0.0, timing=1):
    receiver = make_receiver()
    client = SimpleNamespace(
        context=SimpleNamespace(position=position),
        timing_server=SimpleNamespace(airrelay_rx_count=timing),
        info={"initialVolume": -24.0},
    )
    receiver.atv = SimpleNamespace(stream=SimpleNamespace(
        playback_manager=SimpleNamespace(stream_client=client)
    ))
    return receiver, client


class StreamStartTests(unittest.IsolatedAsyncioTestCase):
    async def test_record_and_first_audio_packet_are_required_for_on_air(self) -> None:
        ctx = make_ctx()
        ctx.latency_ms.get = lambda: 400
        receiver, client = connected_receiver()
        runner = SessionRunner(ctx)
        start = asyncio.create_task(runner._on_stream_start(receiver, 1, receiver.atv, 400))
        await asyncio.sleep(0)
        ctx._set_state_for.assert_not_called()
        client.context.position = 0.008
        await asyncio.wait_for(start, 1)
        ctx._set_state_for.assert_called_once_with(receiver, 1, "streaming", "400 ms")
        ctx._adopt_volume.assert_called_once_with(receiver, 1, 20)

    async def test_latency_changed_during_setup_rebuilds_before_marking_live(self) -> None:
        ctx = make_ctx()
        receiver, _ = connected_receiver(position=0.01)
        await SessionRunner(ctx)._on_stream_start(receiver, 1, receiver.atv, 400)
        self.assertTrue(receiver.restart)
        self.assertTrue(receiver.fade_in)
        ctx._stop_stream.assert_called_once_with(receiver, fade_ms=160)
        ctx._set_state_for.assert_not_called()

    async def test_a_fader_move_while_disconnected_wins_over_the_device_value(self) -> None:
        ctx = make_ctx()
        receiver, _ = connected_receiver(position=0.01)
        receiver.volume = 30
        receiver.volume_pending = True
        runner = SessionRunner(ctx)
        await runner._on_stream_start(receiver, receiver.epoch, receiver.atv, 180)
        await asyncio.sleep(0)

        ctx._kick_volume.assert_called_once_with(receiver)
        self.assertFalse(receiver.volume_pending)
        ctx._adopt_volume.assert_not_called()

    async def test_queued_on_air_cannot_mute_after_the_session_was_replaced(self) -> None:
        ctx = make_ctx()
        receiver, _ = connected_receiver(position=0.01)
        runner = SessionRunner(ctx)
        callbacks = []
        ctx.ui = callbacks.append
        await runner._on_stream_start(receiver, receiver.epoch, receiver.atv, 180)
        receiver.atv = object()  # New attempt after a latency change in the same epoch.
        for callback in callbacks:
            callback()
        ctx._set_state_for.assert_not_called()
        ctx._adopt_volume.assert_not_called()

    async def test_missing_device_volume_waits_for_the_first_timing_request(self) -> None:
        ctx = make_ctx()
        receiver, client = connected_receiver(position=0.01, timing=0)
        client.info.clear()
        runner = SessionRunner(ctx)
        start = asyncio.create_task(runner._on_stream_start(receiver, 1, receiver.atv, 180))
        await asyncio.sleep(0)
        ctx._set_state_for.assert_called_once()
        ctx._kick_volume.assert_not_called()
        client.timing_server.airrelay_rx_count = 1
        await asyncio.wait_for(start, 1)
        ctx._kick_volume.assert_called_once_with(receiver)


class SessionRunnerTests(unittest.IsolatedAsyncioTestCase):
    async def _run(self, ctx, *, connect=None, took_over=False):
        """Run one connection generation and stop it at the first reconnect."""
        runner = SessionRunner(ctx)
        runner._watch = AsyncMock(return_value=False)
        receiver = make_receiver()

        published: list[tuple[str, str]] = []

        def publish(receiver_, epoch, state, detail=""):
            # The real loop would retry forever; end it once it decides to.
            published.append((state, detail))
            if state == "reconnecting":
                receiver_.want = False

        ctx._set_state_for.side_effect = publish
        delay = Mock(return_value=0)

        with patch("airrelay.sessions.pyatv.connect", connect or AsyncMock(return_value=_FakeAtv())), \
                patch("airrelay.sessions.prepare_audio_config", side_effect=lambda conf: conf), \
                patch("airrelay.sessions.close_atv", AsyncMock()), \
                patch("airrelay.sessions.set_airplay_latency_ms", side_effect=lambda ms: ms), \
                patch("airrelay.sessions.retry_delay", delay), \
                patch("airrelay.sessions.receiver_took_over", Mock(return_value=took_over)), \
                patch("airrelay.sessions.raop_recent_retransmits", Mock(return_value=0)), \
                patch("airrelay.sessions.raop_timing_rx_count", Mock(return_value=1)):
            await asyncio.wait_for(runner.run(receiver, 1), timeout=5)

        self.delay = delay
        self.published = published
        self.states = [state for state, _ in published]
        return receiver

    async def test_takeover_yields_instead_of_reconnecting(self) -> None:
        ctx = make_ctx()
        await self._run(ctx, took_over=True)

        ctx._end_session.assert_called_once()
        self.assertEqual(ctx._end_session.call_args.args[2], "idle")
        self.assertIn("Yielded", ctx._end_session.call_args.args[3])
        ctx.tray.notify.assert_called_once()
        self.assertNotIn("reconnecting", self.states)

    async def test_receiver_ending_the_stream_reconnects_when_not_a_takeover(self) -> None:
        ctx = make_ctx()
        await self._run(ctx, took_over=False)

        self.assertIn("reconnecting", self.states)
        self.assertNotIn("streaming", self.states)

    async def test_late_connect_cannot_clear_the_new_connections_volume_control(self) -> None:
        ctx = make_ctx()
        receiver = make_receiver()
        runner = SessionRunner(ctx)
        old_atv, current_atv = object(), object()
        connected = asyncio.Event()
        resume = asyncio.Event()

        async def delayed_connect(*args, **kwargs):
            connected.set()
            await resume.wait()
            return old_atv

        with patch("airrelay.sessions.pyatv.connect", delayed_connect), \
                patch("airrelay.sessions.prepare_audio_config", side_effect=lambda conf: conf), \
                patch("airrelay.sessions.close_atv", AsyncMock()) as close:
            old_session = asyncio.create_task(runner.run(receiver, 1))
            await asyncio.wait_for(connected.wait(), 1)
            receiver.epoch = 2
            receiver.atv = current_atv
            volume_task = receiver.volume_task = Mock()
            resume.set()
            await asyncio.wait_for(old_session, 1)

        self.assertIs(receiver.atv, current_atv)
        self.assertIs(receiver.volume_task, volume_task)
        volume_task.cancel.assert_not_called()
        close.assert_awaited_once_with(old_atv)

    async def test_setup_timeout_uses_the_long_retry_ladder(self) -> None:
        ctx = make_ctx()
        connect = AsyncMock(side_effect=TimeoutError("no response to SETUP"))

        await self._run(ctx, connect=connect)

        self.assertTrue(self.delay.called)
        setup_timeout, attempt = self.delay.call_args.args
        self.assertTrue(setup_timeout)
        self.assertGreaterEqual(attempt, 1)
        details = [detail for state, detail in self.published if state == "reconnecting"]
        self.assertTrue(details)
        self.assertIn("Device not responding", details[0])

    async def test_disabling_auto_reconnect_stops_the_switch(self) -> None:
        ctx = make_ctx(auto_reconnect=False)
        receiver = await self._run(ctx, took_over=False)

        self.assertFalse(receiver.want)
        ctx._remember.assert_called()
        self.assertNotIn("reconnecting", self.states)

    async def test_restoring_the_latency_after_two_early_failures(self) -> None:
        ctx = make_ctx()
        ctx._note_low_latency_failure.return_value = "restore"

        await self._run(ctx, took_over=False)

        ctx._set_latency.assert_called_once()
        self.assertEqual(ctx._set_latency.call_args.args[0], 180)


if __name__ == "__main__":
    unittest.main()
