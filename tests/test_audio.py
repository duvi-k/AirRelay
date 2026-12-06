from __future__ import annotations

import array
import asyncio
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import audioop
from pyatv.protocols.raop.audio_source import AudioSource

from airrelay.audio import CaptureHub, LivePcmSource, LocalSpeakerMute, is_virtual_audio_device, to_stereo_s16
from airrelay.config import FRAME_BYTES, TARGET_RATE


class LivePcmSourceTests(unittest.TestCase):
    @staticmethod
    def _silence(ms: int) -> bytes:
        frames = int(TARGET_RATE * ms / 1000)
        return b"\x00" * frames * FRAME_BYTES

    def test_oversized_backlog_is_crossfaded_down(self) -> None:
        source = LivePcmSource()
        source.push(self._silence(300))
        buffered, underruns, partial, trims, peak = source.snapshot()

        self.assertLess(buffered, 40)
        self.assertGreaterEqual(trims, 1)
        self.assertEqual(underruns, 0)
        self.assertEqual(partial, 0)
        self.assertGreaterEqual(peak, 120)

    def test_read_returns_exact_packet_without_underrun(self) -> None:
        async def run() -> bytes:
            source = LivePcmSource()
            source.push(self._silence(100))
            packet = await source.readframes(441)
            self.assertEqual(source.snapshot()[1:3], (0, 0))
            return packet

        self.assertEqual(len(asyncio.run(run())), 441 * FRAME_BYTES)

    def test_read_pads_underrun_and_stop_ends_stream(self) -> None:
        async def run() -> tuple[bytes, bytes]:
            source = LivePcmSource()
            packet = await source.readframes(441)
            self.assertGreater(source.snapshot()[1] + source.snapshot()[2], 0)
            source.stop()
            return packet, await source.readframes(441)

        packet, ended = asyncio.run(run())
        self.assertEqual(len(packet), 441 * FRAME_BYTES)
        self.assertEqual(ended, AudioSource.NO_FRAMES)

    def test_virtual_audio_detection(self) -> None:
        self.assertTrue(is_virtual_audio_device("Steam Streaming Speakers"))
        self.assertTrue(is_virtual_audio_device("CABLE Input (VB-Audio)"))
        self.assertFalse(is_virtual_audio_device("U28G2G6B (NVIDIA High Definition Audio)"))

    def test_starved_source_returns_silence_without_jitter_wait(self) -> None:
        """An idle PC produces no capture data; reads must not run slower than real time."""

        async def run() -> float:
            source = LivePcmSource()
            await asyncio.sleep(0.15)
            started = time.monotonic()
            for _ in range(32):
                packet = await source.readframes(352)
                self.assertEqual(len(packet), 352 * FRAME_BYTES)
            return time.monotonic() - started

        elapsed = asyncio.run(run())
        # 32 packets at the 8 ms jitter wait would take ~256 ms.
        self.assertLess(elapsed, 0.05)

    def test_gain_scales_output(self) -> None:
        async def run() -> bytes:
            source = LivePcmSource()
            source.push(array.array("h", [1000] * (441 * 2)).tobytes())
            source.set_gain(0.5)
            return await source.readframes(441)

        packet = asyncio.run(run())
        samples = array.array("h", packet)
        samples.byteswap()  # _to_audio_samples returns big-endian for AirPlay
        self.assertLess(audioop.max(samples.tobytes(), 2), 600)
        self.assertGreater(audioop.max(samples.tobytes(), 2), 400)


class CaptureHubTests(unittest.TestCase):
    def test_resubscribe_during_teardown_reopens_capture(self) -> None:
        hub = CaptureHub()
        first, second = LivePcmSource(), LivePcmSource()
        opened = threading.Event()
        closing = threading.Event()
        allow_close = threading.Event()
        reopened = threading.Event()

        def close(_audio, _stream):
            closing.set()
            allow_close.wait(5)

        def open_stream(quiet=False):
            if closing.is_set():
                hub._on_audio(b"\x01\x00" * 20, 10, None, 0)
                reopened.set()
            opened.set()
            return Mock(), Mock()

        with patch.object(hub, "_open", side_effect=open_stream), \
                patch.object(hub, "_close", side_effect=close), \
                patch("airrelay.audio.default_render_id", return_value="speakers"):
            try:
                hub.subscribe(first)
                self.assertTrue(opened.wait(3))
                hub.unsubscribe(first)
                self.assertTrue(closing.wait(3))
                hub.subscribe(second)
                allow_close.set()
                self.assertTrue(reopened.wait(3))
                self.assertGreater(second.snapshot()[0], 0)
            finally:
                allow_close.set()
                worker = hub._thread
                hub.shutdown()
                if worker is not None:
                    worker.join(3)


class LocalSpeakerMuteTests(unittest.TestCase):
    def test_switch_output_restores_both_endpoints_without_reinitializing_com(self) -> None:
        first = SimpleNamespace(id="monitor", EndpointVolume=Mock())
        second = SimpleNamespace(id="speakers", EndpointVolume=Mock())
        for device in (first, second):
            device.EndpointVolume.GetMute.return_value = False

        with tempfile.TemporaryDirectory() as directory, \
                patch("airrelay.audio.app_dir", return_value=Path(directory)), \
                patch("airrelay.audio.AudioUtilities.GetSpeakers", side_effect=[first, second]), \
                patch("airrelay.audio.CoInitialize", side_effect=AssertionError("Tk already owns COM")):
            mute = LocalSpeakerMute()
            mute.sync()
            mute.sync(second.id)
            self.assertEqual(mute.device_id, second.id)
            self.assertEqual(first.EndpointVolume.SetMute.call_args_list, [call(1, None), call(0, None)])
            self.assertTrue(mute._marker.exists())
            mute.restore()
            self.assertEqual(second.EndpointVolume.SetMute.call_args_list, [call(1, None), call(0, None)])
            self.assertFalse(mute._marker.exists())


class DownmixTests(unittest.TestCase):
    def test_surround_is_mixed_down_instead_of_dropped(self) -> None:
        # FL FR FC LFE BL BR: the centre channel carries the dialogue.
        frame = array.array("h", [1000, 2000, 3000, 4000, 5000, 6000])
        out = array.array("h")
        out.frombytes(to_stereo_s16(frame.tobytes(), 6))

        self.assertEqual(len(out), 2)
        self.assertEqual(out[0], int(1000 + 3000 * 0.707 + 5000 * 0.707))
        self.assertEqual(out[1], int(2000 + 3000 * 0.707 + 6000 * 0.707))

    def test_a_loud_mix_saturates_instead_of_wrapping(self) -> None:
        frame = array.array("h", [32000, 32000, 32000, 0, 32000, 32000])
        out = array.array("h")
        out.frombytes(to_stereo_s16(frame.tobytes(), 6))

        self.assertEqual(out[0], 32767)

    def test_stereo_and_mono_are_unchanged(self) -> None:
        stereo = array.array("h", [1, 2]).tobytes()
        self.assertEqual(to_stereo_s16(stereo, 2), stereo)
        self.assertEqual(len(to_stereo_s16(array.array("h", [1, 2]).tobytes(), 1)), 8)


if __name__ == "__main__":
    unittest.main()
