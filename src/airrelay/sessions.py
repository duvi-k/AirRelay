"""The pyatv side of a connection: connect, stream, watch, reconnect.

Split out of ``main.py`` so the reconnect machinery can be read (and later
tested) without the Tk widgets. The runner holds the application as ``ctx`` and
only reaches it through the same methods the UI already uses.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time

import pyatv
from pyatv import const
from pyatv.protocols.airplay.utils import dbfs_to_pct

from airrelay.audio import LivePcmSource
from airrelay.config import APP_NAME, DEFAULT_LATENCY_MS
from airrelay.pyatv_support import (
    SCREEN_PIN,
    ScreenPinCancelled,
    close_atv,
    is_auth_error,
    is_mac_receiver,
    is_screen_pin_error,
    prepare_audio_config,
    raop_link_dead,
    raop_recent_retransmits,
    raop_stream_client,
    raop_stream_position,
    raop_timing_rx_count,
    raop_transport_closed,
    set_airplay_latency_ms,
)
from airrelay.session import Receiver, receiver_took_over, retry_delay
from airrelay.widgets import ellipsize

# How often to check that the receiver is still there and that audio frames are
# actually moving. A session that silently stops consuming audio otherwise keeps
# the UI on "streaming" forever.
LINK_CHECK_INTERVAL_S = 3.0
LINK_START_GRACE_S = 12.0
LINK_STALL_S = 5.0


class SessionRunner:
    """Drive one connection generation for one receiver."""

    def __init__(self, ctx) -> None:
        self.ctx = ctx

    @staticmethod
    def _set_connection(r: Receiver, atv) -> None:
        # A fader request belongs to the facade it was sent to. A new connection
        # may finish before the old one has torn down its in-flight request.
        if r.volume_task is not None:
            r.volume_task.cancel()
            r.volume_task = None
        r.atv = atv

    async def run(self, r: Receiver, epoch: int) -> None:
        attempt = 0
        while self.ctx._is_current(r, epoch):
            r.pin_prompted = False
            source = LivePcmSource()
            if r.fade_in:
                source.set_gain(0.0)
                source.ramp_gain(1.0, 200)
                r.fade_in = False
            atv = None
            error = ""
            restored = False
            setup_timeout = False
            ended_by_receiver = False
            started = time.monotonic()
            # Assigned inside the try below, but read after it (receiver_took_over).
            # The first attempt can fail before reaching either assignment, which
            # used to raise UnboundLocalError and kill this task for good.
            elapsed = 0.0
            try:
                self.ctx.hub.subscribe(source)
                r.source = source
                ms = set_airplay_latency_ms(self.ctx.latency_ms.get())
                logging.info("connecting to %s (%s), latency=%dms", r.name, r.address, ms)
                atv = await asyncio.wait_for(
                    pyatv.connect(prepare_audio_config(r.conf), self.ctx.worker.loop, storage=await self.ctx.pairing.storage()),
                    timeout=12,
                )
                if not self.ctx._is_current(r, epoch):
                    break
                self._set_connection(r, atv)
                token = None
                if r.screen_pin:
                    self.ctx.ui(
                        lambda: self.ctx._set_state_for(
                            r, epoch, "pairing", "Check the code on the Mac screen"
                        )
                    )
                    token = SCREEN_PIN.set(self.ctx.pairing.screen_pin_prompt(r, epoch))
                try:
                    # Capture starts before the AirPlay handshake finishes. Keep
                    # that stale backlog from becoming permanent end-to-end latency.
                    source.trim_to_target()
                    logging.info(
                        "starting stream to %s with buffer=%.0fms",
                        r.name,
                        source.snapshot()[0],
                    )
                    def trim_after_start(handle=source) -> None:
                        # Bind the source: the loop variable is replaced by the
                        # next reconnect before this timer fires.
                        handle.trim_to_target()
                        logging.info(
                            "post-start buffer for %s=%.0fms",
                            r.name,
                            handle.snapshot()[0],
                        )

                    trim_handle = asyncio.get_running_loop().call_later(1.5, trim_after_start)
                    stream_task = asyncio.ensure_future(
                            atv.stream.stream_file(source)  # pyright: ignore[reportArgumentType]
                        )
                    watch_task = asyncio.ensure_future(
                        self._watch(r, epoch, atv, stream_task)
                    )
                    start_task = asyncio.ensure_future(
                        self._on_stream_start(r, epoch, atv, ms)
                    )
                    try:
                        done, _ = await asyncio.wait(
                            {stream_task, watch_task},
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        if stream_task in done:
                            stream_task.result()
                            # LivePcmSource never ends on its own, so a normal
                            # return means the receiver stopped the session.
                            ended_by_receiver = True
                        else:
                            # The receiver stopped answering or stopped taking
                            # frames. End the stream and let the reconnect path
                            # below rebuild the session.
                            ended_by_receiver = bool(watch_task.result())
                            client = raop_stream_client(atv)
                            if client is not None:
                                client.stop()
                            finished, _ = await asyncio.wait({stream_task}, timeout=5)
                            if not finished:
                                logging.warning(
                                    "stream to %s did not stop; cancelling", r.name
                                )
                                stream_task.cancel()
                                await asyncio.wait({stream_task}, timeout=2)
                    finally:
                        watch_task.cancel()
                        start_task.cancel()
                        trim_handle.cancel()
                finally:
                    if token is not None:
                        SCREEN_PIN.reset(token)
                logging.info(
                    "stream to %s ended (underruns=%d, partial=%d, trims=%d, peak=%.0fms, "
                    "capture_overflows=%d)",
                    r.name,
                    source.underruns,
                    source.partial_underruns,
                    source.trim_events,
                    source.max_buffer_ms,
                    self.ctx.hub.input_overflows,
                )
                elapsed = time.monotonic() - started
                latency = self.ctx.latency_ms.get()
                action = None if r.restart else self.ctx._note_low_latency_failure(r, epoch, latency, elapsed)
                if action == "restore":
                    restored = True
                    logging.warning(
                        "latency %dms failed twice; restoring %dms",
                        latency,
                        DEFAULT_LATENCY_MS,
                    )
                    self.ctx.ui(lambda: self.ctx._set_latency(DEFAULT_LATENCY_MS, None))
                elif action == "retry":
                    logging.warning(
                        "latency %dms failed after %.1fs; retrying once",
                        latency,
                        elapsed,
                    )
            except ScreenPinCancelled:
                logging.info("screen pin cancelled for %s", r.name)
                if self.ctx._is_current(r, epoch):
                    self.ctx.ui(lambda: self.ctx._end_session(r, epoch, "idle"))
                return
            except TimeoutError as exc:
                if not self.ctx._is_current(r, epoch):
                    break
                elapsed = time.monotonic() - started
                latency = self.ctx.latency_ms.get()
                # pyatv raises TimeoutError with the exact RTSP step that got no
                # answer ("no response to SETUP ..."). Keep it: without it a
                # stuck receiver is indistinguishable from a rejected latency.
                logging.warning(
                    "connection/stream to %s timed out after %.1fs (latency=%dms): %s",
                    r.name,
                    elapsed,
                    latency,
                    exc or "no response",
                )
                setup_timeout = True
                if elapsed > 30:
                    r.setup_failures = 0
                if atv is not None and raop_timing_rx_count(atv) == 0:
                    # Nothing ever came back from the receiver on the audio
                    # path. A Windows Firewall BLOCK rule (created when the
                    # per-version "allow access" prompt is dismissed) looks
                    # exactly like a wedged HomePod, so name it once.
                    r.setup_failures += 1
                    if r.setup_failures >= 2:
                        self._hint_firewall()
                action = None if r.restart else self.ctx._note_low_latency_failure(r, epoch, latency, 0.0)
                if action == "restore":
                    restored = True
                    logging.warning(
                        "latency %dms timed out twice; restoring %dms",
                        latency,
                        DEFAULT_LATENCY_MS,
                    )
                    self.ctx.ui(lambda: self.ctx._set_latency(DEFAULT_LATENCY_MS, None))
                elif action == "retry":
                    logging.warning("latency %dms timed out; retrying once", latency)
                error = "Connection timed out - is the speaker awake?"
            except Exception as exc:
                if not self.ctx._is_current(r, epoch):
                    break
                if is_auth_error(exc):
                    logging.info("%s requires authentication (%s)", r.name, exc)
                    service = r.conf.get_service(const.Protocol.RAOP)
                    if service is not None and service.requires_password:
                        self.ctx.ui(lambda: self.ctx.pairing.request_auth(r, epoch, "password"))
                        return
                    # HTTP 470 is the one-time code. A saved password is a different prompt.
                    # Asking again is correct: the code is only good for this connection.
                    if is_screen_pin_error(exc) or r.screen_pin or is_mac_receiver(r.conf):
                        prompted = r.pin_prompted
                        if r.screen_pin and not prompted:
                            self.ctx.ui(
                                lambda: self.ctx._end_session(
                                    r, epoch, "error", "Could not request a code, try again"
                                )
                            )
                            return
                        r.screen_pin = True
                        detail = "Wrong code; check the new code on screen" if prompted else "Check the code on the Mac screen"
                        self.ctx.ui(
                            lambda d=detail: self.ctx._set_state_for(r, epoch, "pairing", d)
                        )
                        await asyncio.sleep(0.4)
                        if not self.ctx._is_current(r, epoch):
                            break
                        continue
                    self.ctx.ui(lambda: self.ctx.pairing.request_auth(r, epoch, "pair"))
                    return  # (finally still runs) skip the trailing "idle" so the pairing state stays visible
                logging.exception("stream to %s failed", r.name)
                error = str(exc) or type(exc).__name__
            finally:
                source.stop()
                self.ctx.hub.unsubscribe(source)
                if r.source is source:
                    r.source = None
                if atv is not None and r.atv is atv:
                    self._set_connection(r, None)
                if atv is not None:
                    await close_atv(atv)
            if not self.ctx._is_current(r, epoch):
                break
            if r.restart:
                r.restart = False
                attempt = 0
                self.ctx.ui(lambda: self.ctx._set_state_for(r, epoch, "connecting"))
                # The old source has just faded out and sent TEARDOWN. Use a
                # short settle instead of the old 0.8 s so a latency change is
                # immediate; if the receiver still holds the session, the normal
                # reconnect/retry path handles it.
                await asyncio.sleep(0.15)
                continue
            if (
                not restored
                and receiver_took_over(elapsed, raop_recent_retransmits(), ended_by_receiver)
            ):
                # Another sender (iPhone, Mac) took the speaker over. Do not
                # reconnect: the two senders would keep kicking each other off
                # the HomePod. Stay idle until the switch is turned on again.
                logging.info(
                    "receiver ended the session after %.1fs without loss; "
                    "yielding to another sender",
                    elapsed,
                )
                self.ctx.ui(
                    lambda: self.ctx._end_session(
                        r, epoch, "idle", "Yielded · another device is playing"
                    )
                )

                def yield_notice() -> None:
                    try:
                        self.ctx.tray.notify(
                            "Another device took the speaker; AirRelay stepped aside. Tap ON to reconnect.",
                            APP_NAME,
                        )
                    except Exception:
                        logging.exception("yield notification")

                self.ctx.ui(yield_notice)
                return
            if restored:
                error = f"Latency too low; restored to {DEFAULT_LATENCY_MS} MS"
            if not self.ctx.auto_reconnect.get():
                r.want = False
                self.ctx.ui(self.ctx._remember)
                self.ctx.ui(
                    lambda e=error: self.ctx._set_state_for(
                        r, epoch, "error" if e else "idle", e
                    )
                )
                return
            attempt = 0 if time.monotonic() - started > 30 else attempt + 1
            # A receiver that stopped answering RTSP (sleeping, stale session,
            # Wi-Fi dropout) needs room to recover: retrying every 3 s keeps a
            # wedged HomePod busy. Setup timeouts start at 5 s and cap at 20 s;
            # a session that actually played only needs the short ladder.
            delay = retry_delay(setup_timeout, attempt)
            if restored:
                detail = f"Latency too low; restored to {DEFAULT_LATENCY_MS} MS, retrying in {delay}s"
            elif setup_timeout and error:
                detail = f"Device not responding, retrying in {delay}s"
            else:
                detail = f"{ellipsize(error, 16)}, retrying in {delay}s" if error else f"Connection lost, retrying in {delay}s"
            self.ctx.ui(lambda d=detail: self.ctx._set_state_for(r, epoch, "reconnecting", d))
            await asyncio.sleep(delay)
            if self.ctx._is_current(r, epoch):
                self.ctx.ui(lambda: self.ctx._set_state_for(r, epoch, "connecting"))
        self.ctx.ui(lambda: self.ctx._set_state_for(r, epoch, "idle"))

    async def _watch(self, r: Receiver, epoch: int, atv, stream_task) -> bool:
        """Restart a stream whose receiver went away or stopped consuming frames.

        pyatv never notices either case on its own: RAOP audio is UDP, so a silent
        receiver only means the packets are dropped, and pyatv's send pacing is
        measured against its own clock rather than the receiver's.

        Returns True when the receiver closed the RTSP connection itself.
        """
        baseline: tuple[float, float] | None = None
        while not stream_task.done():
            await asyncio.sleep(LINK_CHECK_INTERVAL_S)
            if stream_task.done() or not self.ctx._is_current(r, epoch):
                return False
            reason = ""
            if raop_link_dead(atv):
                reason = "Device closed the connection"
            else:
                position = raop_stream_position(atv)
                now = time.monotonic()
                if position is not None and position > 0:
                    r.setup_failures = 0
                    if baseline is None or position < baseline[1]:
                        # The handshake is done; measure drift from here so slow
                        # RTSP setup never looks like a stalled stream.
                        baseline = (now, position)
                    elapsed = now - baseline[0]
                    if elapsed >= LINK_START_GRACE_S:
                        lag = elapsed - (position - baseline[1])
                        if lag > LINK_STALL_S:
                            reason = f"Stream lagging {lag:.0f}s"
            if reason:
                logging.warning("%s for %s; restarting stream", reason, r.name)
                self.ctx.ui(lambda reason=reason: self.ctx._set_state_for(r, epoch, "reconnecting", reason))
                return raop_transport_closed(atv)
        return False

    async def _on_stream_start(self, r: Receiver, epoch: int, atv, latency_ms: int) -> None:
        """Wait for RECORD, FLUSH and the first audio packet before muting the PC."""
        def current() -> bool:
            # Automatic retries and latency changes reuse the same epoch.
            return self.ctx._is_current(r, epoch) and r.atv is atv and not r.restart

        while current() and (raop_stream_position(atv) or 0) <= 0:
            await asyncio.sleep(0.1)
        if not current():
            return

        client = raop_stream_client(atv)
        initial = (getattr(client, "info", None) or {}).get("initialVolume")
        pct = round(dbfs_to_pct(initial)) if isinstance(initial, (int, float)) else None

        def mark_live() -> None:
            if not current():
                return
            if self.ctx.latency_ms.get() != latency_ms:
                # The setting changed during the handshake. The active-session
                # latency handler could not rebuild this connection at the time.
                r.restart = True
                r.fade_in = True
                self.ctx._stop_stream(r, fade_ms=160)
                return
            if pct is not None and not r.volume_pending:
                logging.info("device volume for %s: %.1f dBFS -> %d%%", r.name, initial, pct)
                self.ctx._adopt_volume(r, epoch, pct)
            self.ctx._set_state_for(r, epoch, "streaming", f"{latency_ms} ms")

        self.ctx.ui(mark_live)

        def push_saved_volume() -> None:
            if current() and (r.volume_pending or pct is None):
                r.volume_pending = False
                self.ctx.worker.loop.call_soon_threadsafe(self.ctx._kick_volume, r)

        # The device may start its timing requests later. Keep the normal
        # fader sender in charge of writes, including edits made during SETUP.
        for _ in range(40):
            if not current():
                return
            if raop_timing_rx_count(atv) > 0:
                self.ctx.ui(push_saved_volume)
                return
            await asyncio.sleep(0.25)

    def _hint_firewall(self) -> None:
        """One tray hint per run when the receiver never answers on the audio path."""
        if self.ctx._firewall_hint_shown:
            return
        self.ctx._firewall_hint_shown = True
        logging.warning(
            "receiver sent no packets on the audio path; Windows Firewall may block %s",
            sys.executable,
        )

        def show() -> None:
            self.ctx.set_status("NET / no data from the speaker · check the firewall")
            try:
                self.ctx.tray.notify(
                    "Repeated connection timeouts with no data from the speaker. "
                    "Allow AirRelay through Windows Firewall (a new version asks on first run; choose Allow).",
                    APP_NAME,
                )
            except Exception:
                logging.exception("firewall hint notification")

        self.ctx.ui(show)

