"""Windows loopback capture and the real-time PCM source consumed by pyatv."""

from __future__ import annotations

import array
import asyncio
import logging
import threading
import time
from typing import Any

import audioop
import pyaudiowpatch as pyaudio
from comtypes import CoInitialize, CoUninitialize
from pyatv.interface import MediaMetadata
from pyatv.protocols.raop.audio_source import AudioSource, _to_audio_samples
from pycaw.pycaw import AudioUtilities

from .config import (
    APP_NAME,
    CAPTURE_STALL_MAX_WAIT_S,
    CAPTURE_STALL_S,
    FRAME_BYTES,
    LOCAL_CROSSFADE_FRAMES,
    LOCAL_JITTER_WAIT_MS,
    LOCAL_MAX_MS,
    LOCAL_STARVED_AFTER_S,
    LOCAL_TARGET_MS,
    SAMPLE_WIDTH,
    TARGET_CHANNELS,
    TARGET_RATE,
    app_dir,
)

SCOPE_SAMPLES = 2048
VIRTUAL_AUDIO_MARKERS = (
    "steam streaming",
    "vb-audio",
    "voicemeeter",
    "virtual audio",
    "virtual cable",
    "cable input",
    "cable output",
    "vac ",
)


def ms_to_bytes(ms: float) -> int:
    return int(TARGET_RATE * ms / 1000) * FRAME_BYTES


def is_virtual_audio_device(name: str | None) -> bool:
    folded = (name or "").casefold()
    return any(marker in folded for marker in VIRTUAL_AUDIO_MARKERS)


class LivePcmSource(AudioSource):
    """Real-time PCM fed by the capture thread.

    pyatv treats an empty read as end-of-stream, so underruns are padded with
    silence. Only stop() may end the stream.
    """

    def __init__(self) -> None:
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._closed = False
        self._last_push = time.monotonic()
        self._gain = 1.0
        self._gain_from = 1.0
        self._gain_to = 1.0
        self._gain_start = 0.0
        self._gain_end = 0.0
        self.underruns = 0
        self.partial_underruns = 0
        self.trim_events = 0
        self.max_buffer_ms = 0.0
        self._fade_in_frames = 0

    def push(self, pcm: bytes) -> None:
        with self._lock:
            if self._closed:
                return
            if pcm:
                self._last_push = time.monotonic()
            self._buf += pcm
            self.max_buffer_ms = max(
                self.max_buffer_ms,
                len(self._buf) * 1000 / TARGET_RATE / FRAME_BYTES,
            )
            if len(self._buf) > ms_to_bytes(LOCAL_MAX_MS):
                self._trim_locked()

    def stop(self) -> None:
        with self._lock:
            self._closed = True
            self._buf.clear()

    def set_gain(self, value: float) -> None:
        with self._lock:
            self._gain = max(0.0, min(1.0, float(value)))
            self._gain_from = self._gain_to = self._gain
            self._gain_start = self._gain_end = 0.0

    def ramp_gain(self, target: float, ms: int) -> None:
        """Fade the PCM itself; used around a latency-change session rebuild."""
        with self._lock:
            now = time.monotonic()
            self._gain_from = self._gain_now_locked(now)
            self._gain_to = max(0.0, min(1.0, float(target)))
            self._gain_start = now
            self._gain_end = now + max(0, ms) / 1000

    def _gain_now_locked(self, now: float | None = None) -> float:
        now = time.monotonic() if now is None else now
        if self._gain_end <= self._gain_start:
            self._gain = self._gain_to
        elif now >= self._gain_end:
            self._gain = self._gain_to
        else:
            frac = (now - self._gain_start) / (self._gain_end - self._gain_start)
            self._gain = self._gain_from + (self._gain_to - self._gain_from) * frac
        return self._gain

    def _emit(self, data: bytes) -> bytes:
        with self._lock:
            gain = self._gain_now_locked()
        if data and gain < 0.999:
            data = audioop.mul(data, SAMPLE_WIDTH, gain)
        return _to_audio_samples(data)

    def snapshot(self) -> tuple[float, int, int, int, float]:
        with self._lock:
            buffered_ms = len(self._buf) * 1000 / TARGET_RATE / FRAME_BYTES
        return (
            buffered_ms,
            self.underruns,
            self.partial_underruns,
            self.trim_events,
            self.max_buffer_ms,
        )

    def trim_to_target(self) -> None:
        """Drop capture queued while the AirPlay handshake was still running."""
        with self._lock:
            if not self._closed:
                self._trim_locked()
                self.max_buffer_ms = len(self._buf) * 1000 / TARGET_RATE / FRAME_BYTES

    def _trim_locked(self) -> None:
        target_bytes = ms_to_bytes(LOCAL_TARGET_MS)
        drop_bytes = len(self._buf) - target_bytes
        if drop_bytes <= 0:
            return

        frame_bytes = FRAME_BYTES
        cut = min(target_bytes // 2, len(self._buf) - drop_bytes)
        cut -= cut % frame_bytes
        tail = cut + drop_bytes
        fade_bytes = min(
            LOCAL_CROSSFADE_FRAMES * frame_bytes,
            drop_bytes - drop_bytes % frame_bytes,
            len(self._buf) - tail,
        )
        fade_bytes -= fade_bytes % frame_bytes

        head = self._buf[:cut]
        blended = self._fade(
            self._buf[cut : cut + fade_bytes],
            self._buf[tail : tail + fade_bytes],
        )
        rest = self._buf[tail + fade_bytes :]
        self._buf = bytearray(head + blended + rest)
        self.trim_events += 1

    @staticmethod
    def _fade(old: bytes | bytearray, new: bytes | bytearray) -> bytes:
        if not old or not new:
            return b""
        a = array.array("h", old)
        b = array.array("h", new)
        count = min(len(a), len(b))
        if count == 0:
            return b""
        out = array.array("h", [0]) * count
        denom = max(1, count - 1)
        for i in range(count):
            weight = i / denom
            out[i] = int(a[i] * (1.0 - weight) + b[i] * weight)
        return out.tobytes()

    def _condition(self, data: bytes, complete: bool) -> bytes:
        """Fade across gaps so an underrun does not become a hard click."""
        if self._fade_in_frames and data:
            frames = min(self._fade_in_frames, len(data) // FRAME_BYTES)
            size = frames * FRAME_BYTES
            data = self._fade(b"\x00" * size, data[:size]) + data[size:]
            self._fade_in_frames = 0
        if complete:
            return data

        if data:
            frames = min(LOCAL_CROSSFADE_FRAMES, len(data) // FRAME_BYTES)
            size = frames * FRAME_BYTES
            tail = self._fade(data[-size:], b"\x00" * size)
            data = data[:-size] + tail
        self._fade_in_frames = LOCAL_CROSSFADE_FRAMES
        return data

    async def readframes(self, nframes: int) -> bytes:
        want = nframes * FRAME_BYTES
        deadline = asyncio.get_running_loop().time() + LOCAL_JITTER_WAIT_MS / 1000
        while True:
            with self._lock:
                if self._closed:
                    return AudioSource.NO_FRAMES
                if len(self._buf) >= want:
                    data = bytes(self._buf[:want])
                    del self._buf[:want]
                else:
                    data = None
                    starved = (
                        not self._buf
                        and time.monotonic() - self._last_push >= LOCAL_STARVED_AFTER_S
                    )
            if data is not None:
                return self._emit(self._condition(data, True))
            if starved:
                # Nothing is playing on the PC, so no capture data is coming.
                # Return a silent packet now: waiting the jitter window for each
                # 8 ms packet would make the stream run slower than real time and
                # slowly starve the receiver. The sender paces silence itself.
                break
            if asyncio.get_running_loop().time() >= deadline:
                break
            # WASAPI delivers in chunks; waiting briefly avoids padding a
            # nearly-complete packet with silence, which is audible as crackle.
            await asyncio.sleep(0.001)

        with self._lock:
            if self._closed:
                return AudioSource.NO_FRAMES
            data = bytes(self._buf[:want])
            del self._buf[:want]
        if len(data) < want:
            if data:
                self.partial_underruns += 1
            else:
                self.underruns += 1
            data = self._condition(data, False)
            data += b"\x00" * (want - len(data))
        else:
            data = self._condition(data, True)
        return self._emit(data)

    async def get_metadata(self) -> MediaMetadata:
        return MediaMetadata(title=APP_NAME, artist="Windows system audio")

    @property
    def sample_rate(self) -> int:
        return TARGET_RATE

    @property
    def channels(self) -> int:
        return TARGET_CHANNELS

    @property
    def sample_size(self) -> int:
        return SAMPLE_WIDTH

    @property
    def duration(self) -> int:
        return 0


def default_render_id() -> str | None:
    try:
        speakers = AudioUtilities.GetSpeakers()
        return speakers.id if speakers is not None else None
    except Exception:
        logging.debug("default render device", exc_info=True)
        return None


def find_loopback_device(audio: pyaudio.PyAudio) -> dict[str, Any]:
    """Return the loopback device that follows the current default output."""
    try:
        return audio.get_default_wasapi_loopback()
    except (LookupError, OSError):
        pass

    wasapi = audio.get_host_api_info_by_type(pyaudio.paWASAPI)
    speakers = audio.get_device_info_by_index(wasapi["defaultOutputDevice"])
    if speakers.get("isLoopbackDevice"):
        return speakers
    for loopback in audio.get_loopback_device_info_generator():
        if speakers["name"] in loopback["name"]:
            return loopback
    raise RuntimeError("No WASAPI loopback device for the default speakers")


# WAVEFORMATEXTENSIBLE channel order for the surround layouts Windows reports
# for a loopback endpoint: FL FR FC LFE BL BR (…SL SR for 7.1). Keeping only the
# front pair dropped the centre channel, i.e. every voice in a 5.1 mix.
_SURROUND_MIX: dict[int, tuple[list[tuple[int, float]], list[tuple[int, float]]]] = {
    4: ([(0, 1.0), (2, 0.707)], [(1, 1.0), (3, 0.707)]),
    6: ([(0, 1.0), (2, 0.707), (4, 0.707)], [(1, 1.0), (2, 0.707), (5, 0.707)]),
    8: (
        [(0, 1.0), (2, 0.707), (4, 0.707), (6, 0.707)],
        [(1, 1.0), (2, 0.707), (5, 0.707), (7, 0.707)],
    ),
}


def _downmix_surround(pcm: bytes, channels: int) -> bytes | None:
    """Mix a surround frame down to stereo, saturating instead of wrapping."""
    layout = _SURROUND_MIX.get(channels)
    if layout is None:
        return None
    frame = channels * SAMPLE_WIDTH
    usable = len(pcm) - len(pcm) % frame
    if not usable:
        return b""
    samples = array.array("h")
    samples.frombytes(pcm[:usable])
    frames = usable // frame

    def side(parts: list[tuple[int, float]]) -> bytes:
        mixed = b"\x00\x00" * frames
        for index, gain in parts:
            channel = samples[index::channels].tobytes()
            if gain != 1.0:
                channel = audioop.mul(channel, SAMPLE_WIDTH, gain)
            mixed = audioop.add(mixed, channel, SAMPLE_WIDTH)
        return mixed

    out = array.array("h", bytes(frames * FRAME_BYTES))
    out[0::2] = array.array("h", side(layout[0]))
    out[1::2] = array.array("h", side(layout[1]))
    return out.tobytes()


def to_stereo_s16(pcm: bytes, channels: int) -> bytes:
    if channels == TARGET_CHANNELS:
        return pcm
    if channels == 1:
        return audioop.tostereo(pcm, SAMPLE_WIDTH, 1, 1)
    if channels > 2:
        mixed = _downmix_surround(pcm, channels)
        if mixed is not None:
            return mixed
    frame = channels * SAMPLE_WIDTH
    src = memoryview(pcm)
    return b"".join(src[i : i + FRAME_BYTES] for i in range(0, len(pcm) - frame + 1, frame))


class CaptureHub:
    """One WASAPI loopback capture shared by every connected receiver."""

    def __init__(self) -> None:
        self._subs: set[LivePcmSource] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._ratecv_state = None
        self._rate = TARGET_RATE
        self._channels = TARGET_CHANNELS
        self.render_id: str | None = None
        self.device_name = ""
        self.virtual_device = False
        self.level = 0.0
        self.scope = b""
        self.last_audio = 0.0
        self.last_callback = 0.0
        self.started_at = 0.0
        self.input_overflows = 0
        self.error: str | None = None

    @property
    def running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def subscribe(self, source: LivePcmSource) -> None:
        with self._lock:
            self._subs.add(source)
            if self._thread is None:
                self._start_capture_locked()

    def _start_capture_locked(self) -> None:
        self.last_callback = self.last_audio = 0.0
        self.started_at = time.monotonic()
        self.level = 0.0
        self.scope = b""
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._capture_worker, args=(self._stop,), daemon=True)
        self._thread.start()

    def _capture_worker(self, stop: threading.Event) -> None:
        try:
            CoInitialize()
            try:
                self._run(stop)
            finally:
                CoUninitialize()
        finally:
            with self._lock:
                if self._thread is threading.current_thread():
                    self._thread = None
                    self.level = 0.0
                    self.scope = b""
                    # A new session can subscribe while WASAPI is still closing.
                    if stop.is_set() and self._subs:
                        self._start_capture_locked()

    def unsubscribe(self, source: LivePcmSource) -> None:
        with self._lock:
            self._subs.discard(source)
            if not self._subs:
                self._stop.set()

    def shutdown(self) -> None:
        with self._lock:
            self._subs.clear()
            self._stop.set()

    def restart_capture(self) -> None:
        """Reopen the loopback device now (after sleep the old one is dead)."""
        with self._lock:
            thread = self._thread
            if thread is None:
                return
            self._stop.set()
        if thread is not threading.current_thread():
            thread.join(timeout=1.5)
        with self._lock:
            # After suspend, a driver can block even in teardown. Normally the
            # worker itself has already handed capture to the replacement.
            if self._subs and self._thread is thread:
                self._start_capture_locked()

    def _on_audio(self, in_data, _frame_count, _time_info, status):
        try:
            self.last_callback = time.monotonic()
            if status:
                self.input_overflows += 1
            pcm = to_stereo_s16(in_data, self._channels)
            if self._rate != TARGET_RATE:
                pcm, self._ratecv_state = audioop.ratecv(
                    pcm,
                    SAMPLE_WIDTH,
                    TARGET_CHANNELS,
                    self._rate,
                    TARGET_RATE,
                    self._ratecv_state,
                )
            self.level = max(self.level * 0.85, audioop.max(pcm, SAMPLE_WIDTH) / 32768) if pcm else 0.0
            if pcm:
                self.last_audio = time.monotonic()
                mono = audioop.tomono(pcm, SAMPLE_WIDTH, 0.5, 0.5)
                self.scope = (self.scope + mono)[-SCOPE_SAMPLES * SAMPLE_WIDTH :]
            with self._lock:
                subs = list(self._subs)
            for sub in subs:
                sub.push(pcm)
        except Exception:
            logging.exception("capture callback")
        return (None, pyaudio.paContinue)

    def _open(self, quiet: bool = False):
        audio = pyaudio.PyAudio()
        try:
            device = find_loopback_device(audio)
            self._channels = int(device["maxInputChannels"]) or 1
            self._rate = int(device["defaultSampleRate"])
            self._ratecv_state = None
            self.input_overflows = 0
            self.device_name = str(device.get("name") or "")
            self.virtual_device = is_virtual_audio_device(self.device_name)
            stream = audio.open(
                format=pyaudio.paInt16,
                channels=self._channels,
                rate=self._rate,
                input=True,
                input_device_index=device["index"],
                frames_per_buffer=max(256, round(self._rate * 0.01)),
                stream_callback=self._on_audio,
            )
            logging.log(
                logging.DEBUG if quiet else logging.INFO,
                "capture opened: %s %dHz %dch%s",
                self.device_name,
                self._rate,
                self._channels,
                " (virtual output)" if self.virtual_device else "",
            )
            return audio, stream
        except Exception:
            audio.terminate()
            raise

    @staticmethod
    def _close(audio, stream) -> None:
        for fn in (
            getattr(stream, "stop_stream", None),
            getattr(stream, "close", None),
            getattr(audio, "terminate", None),
        ):
            if fn is not None:
                try:
                    fn()
                except Exception:
                    logging.debug("stream cleanup", exc_info=True)

    def _run(self, stop: threading.Event) -> None:
        audio = stream = None
        render_id = None
        stall_retry = 0.0
        stalls = 0
        opened_at = 0.0
        while not stop.is_set():
            try:
                if stream is None:
                    if stall_retry and stop.wait(stall_retry):
                        break
                    render_id = default_render_id()
                    self.render_id = render_id
                    audio, stream = self._open(quiet=stalls > 0)
                    self.error = None
                    self.last_callback = time.monotonic()
                    opened_at = self.last_callback
                if stop.wait(0.5):
                    break
                if self.last_callback > opened_at:
                    stalls = 0
                stale = time.monotonic() - self.last_callback
                if default_render_id() != render_id or not stream.is_active():
                    logging.info("default output changed or capture stopped, reopening")
                    self._close(audio, stream)
                    audio = stream = None
                    stall_retry = 0.0
                elif stale > CAPTURE_STALL_S:
                    # No callbacks at all: the endpoint went away (monitor
                    # standby, sleep/resume, driver reset). Reopening is the
                    # only recovery; back off so a permanently absent device
                    # does not reopen in a tight loop.
                    stalls += 1
                    stall_retry = min(CAPTURE_STALL_MAX_WAIT_S, 2.0 * stalls)
                    log = logging.warning if stalls == 1 else logging.debug
                    log("capture delivered no audio for %.1fs; reopening", stale)
                    self._close(audio, stream)
                    audio = stream = None
            except Exception as exc:
                logging.exception("capture error")
                self.error = str(exc)
                self._close(audio, stream)
                audio = stream = None
                stop.wait(1.0)
        self._close(audio, stream)

    def audio_age(self) -> float | None:
        """Seconds since the last captured buffer, or since capture started.

        Deliberately not reset when the device is reopened: an idle PC and a
        dead endpoint both stop delivering callbacks, so the age is what tells
        the panel whether anything is actually coming in.
        """
        anchor = self.last_audio or self.started_at
        if not anchor:
            return None
        return max(0.0, time.monotonic() - anchor)


class LocalSpeakerMute:
    """Mute and restore endpoints on the Tk thread, where comtypes initialized COM."""

    # Set only while *we* hold the mute, so a killed process can be undone on
    # the next start without overriding a mute the user made themselves.
    MARKER_NAME = "muted.flag"

    def __init__(self) -> None:
        self._volume = None
        self._device_id: str | None = None
        self._was_muted: bool | None = None
        self._marker = app_dir() / self.MARKER_NAME

    @property
    def active(self) -> bool:
        return self._volume is not None

    @property
    def device_id(self) -> str | None:
        return self._device_id

    def mute(self) -> None:
        if self.active:
            return
        speakers = AudioUtilities.GetSpeakers()
        if speakers is None:
            return
        volume = speakers.EndpointVolume
        self._was_muted = bool(volume.GetMute())
        if not self._was_muted:
            volume.SetMute(1, None)
            self._set_marker()
        self._volume = volume
        self._device_id = getattr(speakers, "id", None)

    def sync(self, current: str | None = None) -> None:
        """Follow the default output device without leaving the old one muted."""
        if not self.active:
            self.mute()
            return
        current = default_render_id() if current is None else current
        if current is not None and current != self._device_id:
            self.restore()
            self.mute()

    def restore(self) -> None:
        if self._volume is not None and not self._was_muted:
            try:
                self._volume.SetMute(0, None)
            except Exception:
                logging.exception("restore mute")
            else:
                self._clear_marker()
        self._volume = None
        self._device_id = None
        self._was_muted = None

    def recover_leftover_mute(self) -> bool:
        """Undo a mute a previous process could not restore.

        Task Manager, an install/upgrade, or a crash ends the process without
        the shutdown path, and Windows keeps the endpoint muted. The marker
        only exists when AirRelay was the one that muted, so this never undoes
        a mute the user set.
        """
        if not self._marker.exists():
            return False
        try:
            speakers = AudioUtilities.GetSpeakers()
            if speakers is None:
                return False
            speakers.EndpointVolume.SetMute(0, None)
        except Exception:
            logging.exception("recover local mute")
            return False
        finally:
            self._clear_marker()
        logging.warning("restored local mute left behind by a previous exit")
        return True

    def _set_marker(self) -> None:
        try:
            self._marker.parent.mkdir(parents=True, exist_ok=True)
            self._marker.write_text("1", encoding="utf-8")
        except OSError:
            logging.debug("could not write mute marker", exc_info=True)

    def _clear_marker(self) -> None:
        try:
            self._marker.unlink(missing_ok=True)
        except OSError:
            logging.debug("could not clear mute marker", exc_info=True)
