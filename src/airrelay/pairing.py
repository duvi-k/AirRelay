"""Password and one-time-code pairing for RAOP/AirPlay receivers.

This is a component, not a slice of the application class: it owns the pyatv
credential store and talks to the UI only through the narrow ``PairingHost``
interface below. The dialogs themselves stay with the widgets they belong to.
"""

from __future__ import annotations

import asyncio
import logging
import random
from typing import Protocol

import pyatv
from pyatv import const
from pyatv.storage.memory_storage import MemoryStorage

from airrelay.config import APP_NAME, app_dir
from airrelay.pyatv_support import ScreenPinCancelled, is_auth_error
from airrelay.secure_storage import DpapiFileStorage
from airrelay.session import Receiver
from airrelay.widgets import ellipsize


class PairingHost(Protocol):
    """Everything the pairing flow needs from the application."""

    def _is_current(self, r: Receiver, epoch: int) -> bool: ...
    def _set_state_for(self, r: Receiver, epoch: int, state: str, detail: str = "") -> None: ...
    def _end_session(self, r: Receiver, epoch: int, state: str, detail: str = "") -> None: ...
    def _start_session(self, r: Receiver) -> int: ...
    def _show_window(self) -> None: ...
    def ui(self, fn) -> None: ...
    def _dialog_password(self, r: Receiver) -> str | None: ...
    def _dialog_pair_code(self, r: Receiver) -> str | None: ...
    def _dialog_device_code(self, r: Receiver, code: str) -> bool: ...
    def _dialog_screen_pin(self, r: Receiver) -> str | None: ...
    def _dialog_access_denied(self, r: Receiver, where: str) -> None: ...


class PairingFlow:
    """Pair with one receiver, prompting through the host's dialogs."""

    def __init__(self, host: PairingHost, worker) -> None:
        self.host = host
        self.worker = worker
        self._storage_cache = None

    @staticmethod
    def auth_is_current(r: Receiver, epoch: int) -> bool:
        return r.want and r.auth_pending and r.epoch == epoch

    def request_auth(self, r: Receiver, epoch: int, mode: str) -> None:
        """Show an auth prompt for the current generation only."""
        if not self.host._is_current(r, epoch):
            return
        r.auth_pending = True
        r.pin_prompted = False
        if mode == "password":
            self.host._set_state_for(r, epoch, "pairing", "Password required")
            password = self.host._dialog_password(r) or ""
            if not self.auth_is_current(r, epoch):
                return
            if not password:
                self.host._end_session(r, epoch, "idle")
                return
            future = self.worker.submit(self._save_password(r, epoch, password))
            future.add_done_callback(
                lambda f: self.host.ui(lambda: self._password_saved(r, epoch, f))
            )
            return

        self.host._set_state_for(r, epoch, "pairing", "Requesting pairing code…")
        future = self.worker.submit(self._pair_begin(r, epoch))
        future.add_done_callback(
            lambda f: self.host.ui(lambda: self._pair_prompt(r, epoch, f))
        )

    async def storage(self):
        """pyatv credential store, loaded once on the worker loop."""
        if self._storage_cache is None:
            storage = DpapiFileStorage(str(app_dir() / "pyatv.conf"), self.worker.loop)
            try:
                await storage.load()
            except Exception:
                # Never overwrite a file we couldn't parse; keep credentials in memory instead.
                logging.exception("load pyatv.conf")
                storage = MemoryStorage()
            self._storage_cache = storage
        return self._storage_cache

    async def _save_password(self, r: Receiver, epoch: int, password: str) -> bool:
        if not self.auth_is_current(r, epoch):
            return False
        storage = await self.storage()
        if not self.auth_is_current(r, epoch):
            return False
        settings = await storage.get_settings(r.conf)
        settings.protocols.raop.password = password
        await storage.save()
        return self.auth_is_current(r, epoch)

    def _password_saved(self, r: Receiver, epoch: int, future) -> None:
        try:
            saved = future.result()
        except Exception as exc:
            if not self.auth_is_current(r, epoch):
                return
            logging.exception("save AirPlay password %s", r.name)
            self.host._end_session(
                r,
                epoch,
                "error",
                f"Could not save the password: {ellipsize(str(exc) or type(exc).__name__, 18)}",
            )
            return
        if not self.auth_is_current(r, epoch):
            return
        if saved:
            self._restart_after_auth(r, epoch)

    async def _pair_begin(self, r: Receiver, epoch: int):
        if not self.auth_is_current(r, epoch):
            return None
        handler = await pyatv.pair(
            r.conf, const.Protocol.RAOP, self.worker.loop,
            storage=await self.storage(), name=APP_NAME,
        )
        try:
            if not self.auth_is_current(r, epoch):
                await handler.close()
                return None
            await handler.begin()
            return handler
        except Exception:
            try:
                await handler.close()
            except Exception:
                logging.exception("close failed pairing handler")
            raise

    def screen_pin_prompt(self, r: Receiver, epoch: int):
        """Return a coroutine the stream task awaits once the Mac is showing a code."""

        async def ask() -> str:
            loop = asyncio.get_running_loop()
            fut: asyncio.Future = loop.create_future()

            def prompt() -> None:
                if not self.host._is_current(r, epoch):
                    if not fut.done():
                        loop.call_soon_threadsafe(fut.set_exception, ScreenPinCancelled())
                    return
                self.host._show_window()
                self.host._set_state_for(r, epoch, "pairing", "Enter the code shown on screen")
                r.pin_prompted = True
                code = self.host._dialog_screen_pin(r)
                if fut.done():
                    return
                if not code:
                    loop.call_soon_threadsafe(fut.set_exception, ScreenPinCancelled())
                else:
                    loop.call_soon_threadsafe(fut.set_result, code)
                    self.host._set_state_for(r, epoch, "connecting", "Verifying the code")

            self.host.ui(prompt)
            return await fut

        return ask

    def _close_pair_handler(self, handler) -> None:
        if handler is None:
            return
        self.worker.submit(handler.close())

    def _pair_prompt(self, r: Receiver, epoch: int, future) -> None:
        try:
            handler = future.result()
        except Exception as exc:
            if not self.auth_is_current(r, epoch):
                return
            logging.exception("pair begin %s", r.name)
            if is_auth_error(exc) or "not authenticated" in str(exc):
                # The receiver refused before showing a code: its AirPlay access control excludes us.
                is_mac = "mac" in str(getattr(r.conf, "device_info", "")).lower()
                where = (
                    "Mac: System Settings → General → AirDrop & Handoff → AirPlay Receiver"
                    if is_mac
                    else "the device's AirPlay settings (Apple TV / HomePod: in the Home app)"
                )
                self.host._end_session(r, epoch, "error", "Device refused access")
                self.host._dialog_access_denied(r, where)
                return
            self.host._end_session(
                r,
                epoch,
                "error",
                f"Pairing failed: {ellipsize(str(exc) or type(exc).__name__, 16)}",
            )
            return
        if handler is None:
            return
        if not self.auth_is_current(r, epoch):
            self._close_pair_handler(handler)
            return
        if handler.device_provides_pin:
            code = self.host._dialog_pair_code(r)
        else:
            offered = f"{random.randint(0, 9999):04d}"
            code = offered if self.host._dialog_device_code(r, offered) else None
        if not self.auth_is_current(r, epoch):
            self._close_pair_handler(handler)
            return
        future = self.worker.submit(self._pair_finish(handler, code))
        future.add_done_callback(
            lambda f: self.host.ui(lambda: self._pair_done(r, epoch, f))
        )

    async def _pair_finish(self, handler, code: str | None) -> bool:
        try:
            if code is None:
                return False
            handler.pin(int(code))
            await handler.finish()
            if handler.has_paired:
                await (await self.storage()).save()  # finish() put the credentials into settings
            return handler.has_paired
        finally:
            await handler.close()

    def _pair_done(self, r: Receiver, epoch: int, future) -> None:
        try:
            paired = future.result()
        except Exception:
            if not self.auth_is_current(r, epoch):
                return
            logging.exception("pair finish %s", r.name)
            self.host._end_session(r, epoch, "error", "Wrong or expired pairing code, try again")
            return
        if not self.auth_is_current(r, epoch):
            return
        if paired:
            logging.info("paired with %s", r.name)
            self._restart_after_auth(r, epoch)
        else:
            self.host._end_session(r, epoch, "idle")

    def _restart_after_auth(self, r: Receiver, epoch: int) -> None:
        if not self.auth_is_current(r, epoch):
            return
        r.auth_pending = False
        self.host._start_session(r)
