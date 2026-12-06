from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

import pyatv

from airrelay.pairing import PairingFlow
from airrelay.session import Receiver


class _Host:
    """The narrow interface PairingFlow talks to; no Tk involved."""

    def __init__(self, *, password=None, pair_code=None, device_accepted=True,
                 screen_pin=None) -> None:
        self.password = password
        self.pair_code = pair_code
        self.device_accepted = device_accepted
        self.screen_pin = screen_pin
        self.states: list[tuple[str, str]] = []
        self.ended: list[tuple[str, str]] = []
        self.restarted: list[Receiver] = []
        self.denied: list[Receiver] = []

    def _is_current(self, r, epoch: int) -> bool:
        return True

    def _set_state_for(self, r, epoch: int, state: str, detail: str = "") -> None:
        self.states.append((state, detail))

    def _end_session(self, r, epoch: int, state: str, detail: str = "") -> None:
        self.ended.append((state, detail))

    def _start_session(self, r) -> int:
        self.restarted.append(r)
        return 1

    def _show_window(self) -> None:
        pass

    def ui(self, fn) -> None:
        fn()

    def _dialog_password(self, r):
        return self.password

    def _dialog_pair_code(self, r):
        return self.pair_code

    def _dialog_device_code(self, r, code: str) -> bool:
        return self.device_accepted

    def _dialog_screen_pin(self, r):
        return self.screen_pin

    def _dialog_access_denied(self, r, where: str) -> None:
        self.denied.append(r)


class _Worker:
    def __init__(self, loop) -> None:
        self.loop = loop

    def submit(self, coro):
        return asyncio.ensure_future(coro)


class _Storage:
    def __init__(self) -> None:
        self.saved = 0
        self.settings = Mock()

    async def get_settings(self, conf):
        return self.settings

    async def save(self) -> None:
        self.saved += 1


def receiver() -> Receiver:
    return Receiver(identifier="aa:bb", conf=object(), name="Speaker",
                    address="192.168.1.9", want=True, epoch=1, auth_pending=False)


class PairingFlowTests(unittest.IsolatedAsyncioTestCase):
    def _flow(self, host, storage=None):
        flow = PairingFlow(host, _Worker(asyncio.get_running_loop()))
        if storage is not None:
            flow._storage_cache = storage
        return flow

    async def _flush(self, times: int = 6) -> None:
        for _ in range(times):
            await asyncio.sleep(0)

    async def test_entering_a_mac_pin_waits_for_the_audio_handshake(self) -> None:
        host = _Host(screen_pin="0123")
        get_pin = self._flow(host).screen_pin_prompt(receiver(), 1)
        self.assertEqual(await get_pin(), "0123")
        self.assertEqual([state for state, _ in host.states], ["pairing", "connecting"])

    async def test_password_is_saved_and_the_session_restarts(self) -> None:
        host = _Host(password="1234")
        storage = _Storage()
        flow = self._flow(host, storage)
        r = receiver()

        flow.request_auth(r, 1, "password")
        await self._flush()

        self.assertEqual(storage.settings.protocols.raop.password, "1234")
        self.assertEqual(storage.saved, 1)
        self.assertEqual(host.restarted, [r])
        self.assertTrue(any(state == "pairing" for state, _ in host.states))

    async def test_cancelled_password_prompt_leaves_the_switch_off(self) -> None:
        host = _Host(password=None)
        flow = self._flow(host, _Storage())
        r = receiver()

        flow.request_auth(r, 1, "password")

        self.assertEqual(host.ended, [("idle", "")])
        self.assertEqual(host.restarted, [])

    async def test_device_provided_code_pairs_and_restarts(self) -> None:
        host = _Host(pair_code="0000")

        class _Handler:
            device_provides_pin = True
            has_paired = True

            def pin(self, code: int) -> None:
                self.code = code

            async def begin(self) -> None:
                pass

            async def finish(self) -> None:
                pass

            async def close(self) -> None:
                pass

        flow = self._flow(host, _Storage())
        r = receiver()

        with patch("airrelay.pairing.pyatv.pair", AsyncMock(return_value=_Handler())):
            flow.request_auth(r, 1, "pair")
            await self._flush(10)

        self.assertEqual(host.denied, [])
        self.assertEqual(host.restarted, [r])

    async def test_refused_access_ends_the_session_with_an_explanation(self) -> None:
        host = _Host()

        flow = self._flow(host, _Storage())
        r = receiver()

        with patch(
            "airrelay.pairing.pyatv.pair",
            AsyncMock(side_effect=pyatv.exceptions.AuthenticationError("denied")),
        ):
            flow.request_auth(r, 1, "pair")
            await self._flush(8)

        self.assertEqual(host.ended[0][0], "error")
        self.assertEqual(host.ended[0][1], "Device refused access")
        self.assertEqual(host.denied, [r])


if __name__ == "__main__":
    unittest.main()
