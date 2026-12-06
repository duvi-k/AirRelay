"""Compatibility layer for the pinned pyatv 0.18.0 private APIs."""

# This module exists to reach into pyatv internals that carry no public export
# marker, so the private-import warning is a false positive here.
# pyright: reportPrivateImportUsage=false

from __future__ import annotations

import asyncio
import collections
import contextvars
import copy
import logging
import threading
import time
from collections.abc import Awaitable, Callable

import pyatv
from pyatv import const
from pyatv.protocols import raop as raop_protocol

from .audio import LivePcmSource
from .config import (
    DEFAULT_LATENCY_MS,
    MAX_LATENCY_MS,
    MIN_LATENCY_MS,
    SAMPLE_WIDTH,
    TARGET_CHANNELS,
    TARGET_RATE,
)


class ScreenPinCancelled(Exception):
    """The user dismissed the on-screen pairing dialog."""


ScreenPinPrompt = Callable[[], Awaitable[str]]
SCREEN_PIN: contextvars.ContextVar[ScreenPinPrompt | None] = contextvars.ContextVar(
    "airrelay_screen_pin", default=None
)


def _latency_frames(ms: int) -> int:
    return max(int(TARGET_RATE * ms / 1000), 4057)


RAOP_LATENCY_FRAMES = _latency_frames(DEFAULT_LATENCY_MS)
AIRPLAY_LATENCY_MIN = max(RAOP_LATENCY_FRAMES // 2, 2205)
AIRPLAY_LATENCY_MAX = RAOP_LATENCY_FRAMES
_PATCHED = False

# The receiver answers /feedback on the same RTSP connection audio uses. A dead
# receiver (sleep, Wi-Fi drop, session teardown) stops answering while our UDP
# audio stream keeps firing into the void, so these misses are the liveness signal.
KEEP_ALIVE_INTERVAL = 10.0  # AirPlay 1 only; AirPlay 2 keeps pyatv's 2 s cadence
KEEP_ALIVE_MISSES = 2
# The receiver also sends NTP timing requests to our timing server while it is
# playing (roughly 3-4 per second, silence included). If those stop, the
# receiver slept or dropped the playback path even when its TCP socket answers.
TIMING_RX_TIMEOUT_S = 30.0
LINK_FAILED_ATTR = "airrelay_link_failed"
KEEP_ALIVE_MISSES_ATTR = "airrelay_keep_alive_misses"

# Receiver retransmit requests are the clearest signal of Wi-Fi jitter/loss.
# Keep a rolling window for the UI and log at most once per second: a bad link
# can produce a dozen requests per second, and logging each one adds disk I/O.
RETRANSMIT_WINDOW_S = 10.0
_retransmit_events: collections.deque[tuple[float, int]] = collections.deque()
_retransmit_last_log = 0.0
# The audio loop appends while the Tk tick prunes; without the lock a popleft
# between the emptiness check and the index raised IndexError.
_retransmit_lock = threading.Lock()


def raop_recent_retransmits(window: float = RETRANSMIT_WINDOW_S) -> int:
    """Packets the receiver had to request again in the recent window."""
    now = time.monotonic()
    with _retransmit_lock:
        while _retransmit_events and now - _retransmit_events[0][0] > window:
            _retransmit_events.popleft()
        return sum(count for _, count in _retransmit_events)


def set_airplay_latency_ms(ms: int) -> int:
    global RAOP_LATENCY_FRAMES, AIRPLAY_LATENCY_MIN, AIRPLAY_LATENCY_MAX
    ms = max(MIN_LATENCY_MS, min(MAX_LATENCY_MS, int(ms)))
    frames = _latency_frames(ms)
    RAOP_LATENCY_FRAMES = frames
    AIRPLAY_LATENCY_MIN = max(frames // 2, 2205)
    AIRPLAY_LATENCY_MAX = frames
    return ms


def prepare_audio_config(conf: pyatv.interface.BaseConfig) -> pyatv.interface.BaseConfig:
    """Enable RAOP; AirPlay only for macOS receivers that need transient pairing.

    AirPlay also creates an MRP remote-control tunnel on Apple TV/HomePod. We
    never use remote control, and that channel intermittently times out during
    reconnect (POST /pair-pin-start), failing the whole connect even though RAOP
    audio would work. Skipping Companion alone is not enough.
    """
    conf = copy.deepcopy(conf)
    protocols = {const.Protocol.RAOP}
    if is_mac_receiver(conf):
        protocols.add(const.Protocol.AirPlay)
    for service in conf.services:
        service.enabled = service.protocol in protocols
    return conf


def is_mac_receiver(conf) -> bool:
    """macOS AirPlay Receiver shows a one-time code instead of using a saved pairing.

    Only the reported operating system counts. Matching "mac" anywhere in the
    device info string also hit unrelated models and enabled the AirPlay
    remote-control tunnel on them, whose POST /pair-pin-start then timed out
    and failed the whole connect.
    """
    info = getattr(conf, "device_info", None)
    if info is None:
        return False
    return getattr(info, "operating_system", None) == const.OperatingSystem.MacOS


def is_screen_pin_error(exc: BaseException | None) -> bool:
    """HTTP 470: the receiver wants the code currently on its screen."""
    while exc is not None:
        if isinstance(exc, pyatv.exceptions.HttpError) and exc.status_code == 470:
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def is_auth_error(exc: BaseException | None) -> bool:
    """Detect missing pairing/password anywhere in an exception's cause chain."""
    while exc is not None:
        if isinstance(exc, pyatv.exceptions.AuthenticationError):
            return True
        if isinstance(exc, pyatv.exceptions.HttpError) and exc.status_code in (401, 403, 470):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


async def raop_set_volume(atv, pct: float) -> None:
    """Set volume through RAOP; the facade default routes to MRP and can time out."""
    try:
        setter = atv.audio.relay("set_volume", [const.Protocol.RAOP])
        await asyncio.wait_for(setter(float(pct), None), timeout=3)
    except Exception:
        logging.exception("set volume")


async def close_atv(atv, timeout: float = 3.0) -> None:
    """Close a pyatv facade without letting a broken device stall reconnect."""
    if atv is None:
        return
    try:
        pending = atv.close()
        if pending:
            await asyncio.wait_for(
                asyncio.gather(*pending, return_exceptions=True),
                timeout=timeout,
            )
    except Exception:
        logging.exception("close device connection")


def raop_stream_client(atv):
    """Return the RAOP StreamClient behind a pyatv facade, if it is streaming."""
    stream = getattr(atv, "stream", None)
    if stream is None:
        return None
    instances = getattr(stream, "instances", None) or [stream]
    for instance in instances:
        client = getattr(getattr(instance, "playback_manager", None), "stream_client", None)
        if client is not None:
            return client
    return None


def raop_timing_rx_count(atv) -> int:
    """Receiver NTP requests seen on this session (0 until RECORD is accepted).

    A session is only live once the receiver starts asking for timing; writing
    SET_PARAMETER into the RTSP connection before that races the SETUP request
    and can make the receiver ignore it.
    """
    client = raop_stream_client(atv)
    server = getattr(client, "timing_server", None)
    return int(getattr(server, "airrelay_rx_count", 0))


def raop_stream_position(atv) -> float | None:
    """Seconds of audio actually sent in the active RAOP session.

    pyatv only watches its own send statistics, so a stream that is stalled while
    every send still succeeds never raises an error. ``context.position`` advances
    with the frames actually sent, which makes a growing gap visible from outside.
    """
    client = raop_stream_client(atv)
    context = getattr(client, "context", None)
    if context is None:
        return None
    try:
        return float(context.position)
    except Exception:
        return None


def raop_transport_closed(atv) -> bool:
    """True only when the receiver itself closed the RTSP connection.

    Distinct from `raop_link_dead()`: a silent receiver keeps the socket open.
    A closed socket right after a live session is how the HomePod hands the
    speaker to another sender (iPhone, Mac).
    """
    client = raop_stream_client(atv)
    if client is None:
        return False
    connection = getattr(getattr(client, "rtsp", None), "connection", None)
    return connection is not None and getattr(connection, "transport", None) is None


def raop_link_dead(atv) -> bool:
    """True when the RTSP session is gone or keep-alive stopped being answered."""
    client = raop_stream_client(atv)
    if client is None:
        return False
    connection = getattr(getattr(client, "rtsp", None), "connection", None)
    if connection is not None and getattr(connection, "transport", None) is None:
        return True
    if bool(getattr(getattr(client, "context", None), LINK_FAILED_ATTR, False)):
        return True
    age = raop_receiver_packet_age(atv)
    return age is not None and age > TIMING_RX_TIMEOUT_S


def raop_receiver_packet_age(atv) -> float | None:
    """Seconds since the receiver last sent a timing/control packet, if any."""
    client = raop_stream_client(atv)
    timing = getattr(client, "timing_server", None)
    last = getattr(timing, "airrelay_last_rx", None)
    count = getattr(timing, "airrelay_rx_count", 0)
    if last is None or count < 2:
        return None
    return max(0.0, time.monotonic() - last)


def _note_keep_alive(context, ok: bool) -> None:
    if ok:
        setattr(context, KEEP_ALIVE_MISSES_ATTR, 0)
        setattr(context, LINK_FAILED_ATTR, False)
        return
    misses = int(getattr(context, KEEP_ALIVE_MISSES_ATTR, 0)) + 1
    setattr(context, KEEP_ALIVE_MISSES_ATTR, misses)
    if misses >= KEEP_ALIVE_MISSES:
        setattr(context, LINK_FAILED_ATTR, True)


def _keep_alive_fatal(exc: BaseException | None, rtsp) -> bool:
    """Only a missing answer means the link is gone.

    An HTTP error (e.g. a receiver that does not implement /feedback) proves the
    receiver is alive, so it must not cause an endless reconnect loop.
    """
    connection = getattr(rtsp, "connection", None)
    if connection is not None and getattr(connection, "transport", None) is None:
        return True
    while exc is not None:
        if isinstance(exc, (OSError, pyatv.exceptions.ConnectionLostError)):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


class _TooSlowFilter(logging.Filter):
    """Keep a stalled stream from writing a 5 MB log every twenty minutes."""

    def __init__(self, interval: float = 10.0) -> None:
        super().__init__()
        self.interval = interval
        self._last = 0.0

    def filter(self, record: logging.LogRecord) -> bool:
        if not record.getMessage().startswith("Too slow to keep up"):
            return True
        now = time.monotonic()
        if now - self._last < self.interval:
            return False
        self._last = now
        return True


def apply_pyatv_patches() -> None:
    """Patch pyatv 0.18.0 private internals used for PCM streaming and low latency."""
    global _PATCHED
    if _PATCHED:
        return

    from pyatv.protocols.raop.protocols import StreamContext, TimingServer
    from pyatv.protocols.raop.stream_client import ControlClient
    from pyatv.support.rtsp import RtspSession

    orig_reset = StreamContext.reset

    def reset(self) -> None:
        orig_reset(self)
        self.latency = RAOP_LATENCY_FRAMES
        setattr(self, LINK_FAILED_ATTR, False)
        setattr(self, KEEP_ALIVE_MISSES_ATTR, 0)

    StreamContext.reset = reset  # type: ignore[method-assign]

    orig_init = StreamContext.__init__

    def init(self) -> None:
        orig_init(self)
        self.latency = RAOP_LATENCY_FRAMES

    StreamContext.__init__ = init  # type: ignore[method-assign]

    orig_setup = RtspSession.setup

    async def setup(self, headers=None, body=None):
        if isinstance(body, dict):
            for item in body.get("streams") or []:
                if isinstance(item, dict) and "latencyMax" in item:
                    item["latencyMin"] = AIRPLAY_LATENCY_MIN
                    item["latencyMax"] = AIRPLAY_LATENCY_MAX
        return await orig_setup(self, headers=headers, body=body)

    RtspSession.setup = setup  # type: ignore[method-assign]

    # Retransmit requests are a direct indication that the receiver missed audio.
    orig_retransmit = ControlClient._retransmit_lost_packets

    def retransmit_lost_packets(self, request, addr):
        global _retransmit_last_log
        now = time.monotonic()
        with _retransmit_lock:
            _retransmit_events.append((now, int(request.lost_packets)))
        if now - _retransmit_last_log >= 1.0:
            _retransmit_last_log = now
            logging.info(
                "RAOP retransmit: %d packets in %.0fs (first_seq=%d)",
                raop_recent_retransmits(),
                RETRANSMIT_WINDOW_S,
                request.lost_seqno,
            )
        return orig_retransmit(self, request, addr)

    ControlClient._retransmit_lost_packets = retransmit_lost_packets  # type: ignore[method-assign]

    # The receiver's NTP timing requests are the strongest proof that it is
    # still playing. Record them so the UI watchdog can notice a receiver that
    # kept the TCP socket open but went to sleep.
    orig_timing_rx = TimingServer.datagram_received

    def timing_received(self, data, addr):
        self.airrelay_last_rx = time.monotonic()
        self.airrelay_rx_count = getattr(self, "airrelay_rx_count", 0) + 1
        return orig_timing_rx(self, data, addr)

    TimingServer.datagram_received = timing_received  # type: ignore[method-assign]

    # pyatv treats feedback as best effort: a dead receiver only produces a debug
    # line and the audio loop keeps running, so the UI stays "streaming" forever.
    # Record consecutive misses on the stream context for the UI watchdog.
    from pyatv.protocols.raop.protocols.airplayv1 import AirPlayV1
    from pyatv.protocols.raop.protocols.airplayv2 import FEEDBACK_INTERVAL, AirPlayV2

    async def keep_alive_v1(self) -> None:
        while True:
            try:
                await asyncio.sleep(KEEP_ALIVE_INTERVAL)
                await self.rtsp.feedback()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if _keep_alive_fatal(exc, self.rtsp):
                    _note_keep_alive(self.context, False)
                logging.warning("RAOP keep-alive failed: %s", exc)
                if getattr(self.context, LINK_FAILED_ATTR, False):
                    return
            else:
                _note_keep_alive(self.context, True)

    AirPlayV1._send_keep_alive = keep_alive_v1  # type: ignore[method-assign]

    async def feedback_loop_v2(self) -> None:
        while True:
            try:
                await self.rtsp.feedback()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if _keep_alive_fatal(exc, self.rtsp):
                    _note_keep_alive(self.context, False)
                logging.debug("feedback failed: %s", exc)
                if getattr(self.context, LINK_FAILED_ATTR, False):
                    return
            else:
                _note_keep_alive(self.context, True)
            await asyncio.sleep(FEEDBACK_INTERVAL)

    AirPlayV2._feedback_task_loop = feedback_loop_v2  # type: ignore[method-assign]

    logging.getLogger("pyatv.protocols.raop.stream_client").addFilter(_TooSlowFilter())

    # Let stream_file() accept LivePcmSource directly, skipping the
    # MP3 encode -> miniaudio decode round trip.
    orig_open_source = raop_protocol.open_source

    async def open_source(source, sample_rate, channels, sample_size):
        if isinstance(source, LivePcmSource):
            if (sample_rate, channels, sample_size) != (
                TARGET_RATE,
                TARGET_CHANNELS,
                SAMPLE_WIDTH,
            ):
                raise RuntimeError(
                    f"Unsupported audio format requested by the device: {sample_rate}Hz/{channels}ch/"
                    f"{sample_size * 8}bit"
                )
            return source
        return await orig_open_source(source, sample_rate, channels, sample_size)

    raop_protocol.open_source = open_source

    # macOS AirPlay Receiver shows a 4-digit code and answers the transient
    # pairing flag with HTTP 470. Pair on the stream connection itself.
    from pyatv.auth import hap_tlv8
    from pyatv.protocols.airplay.auth.hap import _AIRPLAY_HEADERS
    from pyatv.protocols.airplay.auth.hap_transient import (
        AirPlayHapTransientPairVerifyProcedure,
    )

    orig_verify = AirPlayHapTransientPairVerifyProcedure.verify_credentials

    async def verify_credentials(self) -> bool:
        ask = SCREEN_PIN.get()
        if ask is None:
            return await orig_verify(self)
        self.srp.initialize()
        await self.http.post("/pair-pin-start", headers=_AIRPLAY_HEADERS)
        resp = await self.http.post(
            "/pair-setup",
            body=hap_tlv8.write_tlv(
                {
                    hap_tlv8.TlvValue.Method: b"\x00",
                    hap_tlv8.TlvValue.SeqNo: b"\x01",
                }
            ),
            headers=_AIRPLAY_HEADERS,
        )
        if not isinstance(resp.body, bytes):
            raise pyatv.exceptions.InvalidResponseError(
                f"got unexpected response: {resp.body}"
            )
        pairing = hap_tlv8.read_tlv(resp.body)
        if hap_tlv8.TlvValue.Error in pairing:
            raise pyatv.exceptions.AuthenticationError("pair-setup rejected")
        self.srp.step1(int(await ask()))
        pub_key, proof = self.srp.step2(
            pairing[hap_tlv8.TlvValue.PublicKey],
            pairing[hap_tlv8.TlvValue.Salt],
        )
        resp = await self.http.post(
            "/pair-setup",
            body=hap_tlv8.write_tlv(
                {
                    hap_tlv8.TlvValue.SeqNo: b"\x03",
                    hap_tlv8.TlvValue.PublicKey: pub_key,
                    hap_tlv8.TlvValue.Proof: proof,
                }
            ),
            headers=_AIRPLAY_HEADERS,
        )
        body = resp.body if isinstance(resp.body, bytes) else b""
        if body and hap_tlv8.TlvValue.Error in hap_tlv8.read_tlv(body):
            raise pyatv.exceptions.AuthenticationError("screen pin rejected")
        return True

    AirPlayHapTransientPairVerifyProcedure.verify_credentials = verify_credentials  # type: ignore[method-assign]
    _PATCHED = True
