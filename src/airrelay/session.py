"""Connection generations and the reconnect policy.

Everything in this module is pure: it answers "what should happen next" from
what the stream just did, with no pyatv session, Tk widget or thread involved.
The runtime that drives pyatv lives in ``sessions.py``; keeping the decisions
here makes the retry ladders testable without a receiver on the network.
"""

# pyatv exposes BaseConfig through pyatv.interface without a public export marker.
# pyright: reportPrivateImportUsage=false

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import pyatv

from .audio import LivePcmSource
from .config import DEFAULT_LATENCY_MS, YIELD_MAX_RETRANSMITS

# A session below the recommended latency that dies this quickly is below the
# receiver's/network's jitter tolerance; going straight back to the same value
# only produces a silent reconnect loop.
LOW_LATENCY_GRACE_S = 15.0

# A setup that never completes gets more room each time: a receiver that
# stopped answering RTSP (sleeping, stale session, Wi-Fi dropout) stays busy
# when it is retried every few seconds.
SETUP_RETRY_BASE_S = 2
SETUP_RETRY_STEP_S = 3
SETUP_RETRY_MAX_S = 20
PLAYED_RETRY_BASE_S = 1
PLAYED_RETRY_STEP_S = 2
PLAYED_RETRY_MAX_S = 10


@dataclass
class Receiver:
    identifier: str
    conf: pyatv.interface.BaseConfig
    name: str
    address: str
    volume: int = 50
    want: bool = False
    restart: bool = False
    state: str = "idle"
    detail: str = ""
    atv: Any = None  # pyatv facade; its surface is dynamic across versions
    source: LivePcmSource | None = None
    future: object = None
    widgets: dict = field(default_factory=dict)
    volume_task: asyncio.Task | None = None
    screen_pin: bool = False  # receiver shows a one-time code (macOS AirPlay)
    pin_prompted: bool = False
    auth_pending: bool = False
    epoch: int = 0
    low_latency_failures: int = 0
    fade_in: bool = False
    setup_failures: int = 0
    last_seen: float = 0.0  # monotonic time of the last successful scan
    volume_pending: bool = False  # the fader moved while the device was off


def receiver_took_over(elapsed: float, retransmits: int, receiver_closed: bool) -> bool:
    """Did another AirPlay sender take the speaker from us?

    The receiver ends our session when another sender claims it: either the
    stream task returns on its own (``LivePcmSource`` never ends by itself) or
    it closes our RTSP connection. A Wi-Fi dropout produces a retransmit burst
    just before the session dies; a takeover does not. Reconnecting after a
    takeover is what makes AirRelay and an iPhone fight over the HomePod, so
    treat the quiet case as "the user switched device".
    """
    return receiver_closed and elapsed >= 5.0 and retransmits < YIELD_MAX_RETRANSMITS


def retry_delay(setup_timeout: bool, attempt: int) -> int:
    """Seconds to wait before the next connection attempt."""
    if setup_timeout:
        return min(
            SETUP_RETRY_MAX_S, SETUP_RETRY_BASE_S + attempt * SETUP_RETRY_STEP_S
        )
    return min(
        PLAYED_RETRY_MAX_S, PLAYED_RETRY_BASE_S + attempt * PLAYED_RETRY_STEP_S
    )


def low_latency_failed(latency_ms: int, elapsed: float) -> bool:
    """A sub-default latency that died almost immediately is not the receiver's fault."""
    return latency_ms < DEFAULT_LATENCY_MS and elapsed < LOW_LATENCY_GRACE_S


def next_low_latency_action(
    failures: int, latency_ms: int, elapsed: float
) -> tuple[str | None, int]:
    """Decide what a finished session means for the latency setting.

    Returns ``("retry", n)`` after one early failure at a low latency,
    ``("restore", 0)`` after two in a row (the value is below what this link
    can carry), and ``(None, 0)`` when the session lived long enough that the
    setting is not the suspect.
    """
    if not low_latency_failed(latency_ms, elapsed):
        return None, 0
    if failures + 1 >= 2:
        return "restore", 0
    return "retry", failures + 1
