from __future__ import annotations

import asyncio
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pyatv.exceptions
from pyatv import const

from airrelay.pyatv_support import (
    LINK_FAILED_ATTR,
    TIMING_RX_TIMEOUT_S,
    _keep_alive_fatal,
    is_auth_error,
    is_screen_pin_error,
    prepare_audio_config,
    raop_link_dead,
    raop_receiver_packet_age,
    raop_recent_retransmits,
    raop_set_volume,
    raop_stream_position,
    raop_timing_rx_count,
    raop_transport_closed,
)

_UNSET = object()


def _fake_atv(
    transport=_UNSET,
    link_failed: bool = False,
    position=1.0,
    timing_age: float | None = None,
    timing_count: int = 2,
):
    context = SimpleNamespace()
    context.position = position
    setattr(context, LINK_FAILED_ATTR, link_failed)
    timing = SimpleNamespace(airrelay_rx_count=timing_count)
    if timing_age is not None:
        timing.airrelay_last_rx = time.monotonic() - timing_age
    client = SimpleNamespace(
        rtsp=SimpleNamespace(connection=SimpleNamespace(transport=transport)),
        context=context,
        timing_server=timing,
    )
    stream = SimpleNamespace(
        instances=[SimpleNamespace(playback_manager=SimpleNamespace(stream_client=client))]
    )
    return SimpleNamespace(stream=stream)


class LinkHealthTests(unittest.TestCase):
    def test_closed_rtsp_connection_is_dead(self) -> None:
        self.assertTrue(raop_link_dead(_fake_atv(transport=None)))

    def test_unanswered_keep_alive_is_dead(self) -> None:
        self.assertTrue(raop_link_dead(_fake_atv(link_failed=True)))

    def test_silent_receiver_is_dead(self) -> None:
        self.assertTrue(
            raop_link_dead(_fake_atv(timing_age=TIMING_RX_TIMEOUT_S + 5))
        )

    def test_receiver_packets_keep_link_alive(self) -> None:
        self.assertFalse(raop_link_dead(_fake_atv(timing_age=1.0)))
        self.assertFalse(raop_link_dead(_fake_atv(timing_age=30.0, timing_count=1)))

    def test_receiver_packet_age(self) -> None:
        age = raop_receiver_packet_age(_fake_atv(timing_age=4.0))
        self.assertIsNotNone(age)
        self.assertGreaterEqual(age, 3.9)
        self.assertIsNone(raop_receiver_packet_age(_fake_atv()))

    def test_healthy_connection_is_alive(self) -> None:
        self.assertFalse(raop_link_dead(_fake_atv()))

    def test_missing_client_is_not_reported_dead(self) -> None:
        self.assertFalse(raop_link_dead(SimpleNamespace(stream=None)))

    def test_position_reports_sent_audio(self) -> None:
        self.assertAlmostEqual(raop_stream_position(_fake_atv(position=12.5)), 12.5)

    def test_transport_closed_only_when_the_peer_closed(self) -> None:
        self.assertTrue(raop_transport_closed(_fake_atv(transport=None)))
        self.assertFalse(raop_transport_closed(_fake_atv()))
        # A silent receiver keeps the socket open; that is a dead link, not a takeover.
        self.assertTrue(raop_link_dead(_fake_atv(timing_age=TIMING_RX_TIMEOUT_S + 5)))
        self.assertFalse(
            raop_transport_closed(_fake_atv(timing_age=TIMING_RX_TIMEOUT_S + 5))
        )
        self.assertFalse(raop_transport_closed(SimpleNamespace(stream=None)))

    def test_position_is_unknown_before_first_packet(self) -> None:
        self.assertIsNone(raop_stream_position(SimpleNamespace(stream=None)))

    def test_timing_packets_prove_the_session_is_live(self) -> None:
        self.assertEqual(raop_timing_rx_count(_fake_atv(timing_count=7)), 7)
        self.assertEqual(raop_timing_rx_count(SimpleNamespace(stream=None)), 0)

    def test_recent_retransmits_only_counts_the_window(self) -> None:
        from airrelay import pyatv_support

        pyatv_support._retransmit_events.clear()
        now = time.monotonic()
        pyatv_support._retransmit_events.extend([(now - 30, 7), (now, 5)])
        try:
            self.assertEqual(raop_recent_retransmits(10), 5)
        finally:
            pyatv_support._retransmit_events.clear()

    def test_timeout_means_the_link_is_gone(self) -> None:
        rtsp = SimpleNamespace(connection=SimpleNamespace(transport=object()))
        self.assertTrue(_keep_alive_fatal(TimeoutError("no response"), rtsp))

    def test_http_error_means_the_receiver_is_still_alive(self) -> None:
        rtsp = SimpleNamespace(connection=SimpleNamespace(transport=object()))
        self.assertFalse(_keep_alive_fatal(pyatv.exceptions.HttpError("missing", 404), rtsp))

    def test_closed_connection_is_always_fatal(self) -> None:
        rtsp = SimpleNamespace(connection=SimpleNamespace(transport=None))
        self.assertTrue(_keep_alive_fatal(RuntimeError("not connected"), rtsp))


class AudioConfigTests(unittest.TestCase):
    @staticmethod
    def _conf(operating_system, model: str = ""):
        services = [
            SimpleNamespace(protocol=protocol, enabled=True)
            for protocol in (
                const.Protocol.RAOP,
                const.Protocol.AirPlay,
                const.Protocol.Companion,
            )
        ]
        return SimpleNamespace(
            services=services,
            device_info=SimpleNamespace(operating_system=operating_system, model=model),
        )

    def test_apple_tv_and_homepod_use_raop_only(self) -> None:
        conf = prepare_audio_config(self._conf(const.OperatingSystem.TvOS))
        enabled = {service.protocol for service in conf.services if service.enabled}
        self.assertEqual(enabled, {const.Protocol.RAOP})

    def test_mac_keeps_airplay_for_screen_pin(self) -> None:
        conf = prepare_audio_config(self._conf(const.OperatingSystem.MacOS))
        enabled = {service.protocol for service in conf.services if service.enabled}
        self.assertEqual(enabled, {const.Protocol.RAOP, const.Protocol.AirPlay})

    def test_mac_like_model_name_does_not_enable_airplay(self) -> None:
        # The old check matched "mac" anywhere in the device info string, so a
        # non-macOS model whose name contains it got the unused RC tunnel too.
        conf = prepare_audio_config(self._conf(const.OperatingSystem.TvOS, model="MacCinema"))
        enabled = {service.protocol for service in conf.services if service.enabled}
        self.assertEqual(enabled, {const.Protocol.RAOP})


class ErrorClassificationTests(unittest.TestCase):
    def test_auth_error_found_in_cause_chain(self) -> None:
        inner = pyatv.exceptions.HttpError("denied", 401)
        outer = RuntimeError("connect failed")
        outer.__cause__ = inner
        self.assertTrue(is_auth_error(outer))
        self.assertFalse(is_auth_error(RuntimeError("other")))
        self.assertFalse(is_auth_error(None))

    def test_screen_pin_is_http_470_only(self) -> None:
        self.assertTrue(is_screen_pin_error(pyatv.exceptions.HttpError("pin", 470)))
        self.assertFalse(is_screen_pin_error(pyatv.exceptions.HttpError("denied", 401)))


class RaopVolumeTests(unittest.TestCase):
    def test_volume_goes_through_raop_relay(self) -> None:
        setter = AsyncMock()
        atv = Mock()
        atv.audio.relay.return_value = setter

        asyncio.run(raop_set_volume(atv, 42))

        atv.audio.relay.assert_called_once_with("set_volume", [const.Protocol.RAOP])
        setter.assert_awaited_once_with(42.0, None)
        atv.audio.set_volume.assert_not_called()

    def test_failure_is_swallowed(self) -> None:
        atv = Mock()
        atv.audio.relay.side_effect = RuntimeError("boom")
        with self.assertLogs(level="ERROR"):
            asyncio.run(raop_set_volume(atv, 10))


if __name__ == "__main__":
    unittest.main()
