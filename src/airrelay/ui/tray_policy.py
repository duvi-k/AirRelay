"""Keeping the notification icon registered and, when Windows agrees, visible.

This is a component: it owns the icon object, the retry timers and the
"no tray" fallback state, and reaches the rest of the application through the
narrow ``TrayHost`` interface below.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Protocol

from airrelay.platform_win import open_taskbar_settings
from airrelay.tray import (
    _ISOLATED_INSTANCE,
    TRAY_ICON_ID,
    lookup_tray_item,
    place_tray_icon_before_system,
    remember_tray_icon,
    tray_icon_is_visible,
    tray_icon_rect,
)

# A force-killed predecessor can still hold the icon slot when the next launch
# starts, so one failed NIM_ADD must not end tray mode for the whole session.
TRAY_ADD_RETRY_S = 30.0
# Re-adding is only for a genuinely missing icon (Explorer restart). Keep it
# slow: a duplicate icon is the bug this guards against.
TRAY_READD_INTERVAL_S = 60.0


class TrayHost(Protocol):
    """What the tray manager needs from the application."""

    def ui(self, fn) -> None: ...
    def after(self, delay_ms: int, fn) -> None: ...
    def closing(self) -> bool: ...
    def panel_hidden(self) -> bool: ...
    def show_panel(self) -> None: ...
    def set_status(self, text: str) -> None: ...
    def enter_no_tray(self) -> None: ...
    def leave_no_tray(self) -> None: ...
    def set_tray_status(self, text: str) -> None: ...
    def ask_taskbar_permission(self) -> bool: ...


class TrayManager:
    """Own the notification icon and decide when to touch it."""

    def __init__(self, icon, host: TrayHost, *, settings: dict, save) -> None:
        self.icon = icon
        self.host = host
        self.settings = settings
        self.save = save
        self.no_tray = False
        self._overflow_noticed = False
        self._hidden_checks = 0
        self._readd_at = 0.0
        self._add_retry_at = 0.0
        self._add_warned = False
        self._announced = False

    # ---------- placement ----------

    def pin(self) -> bool:
        """True when our icon is registered with Explorer, hidden or not.

        Placement is not ours to choose: the "always show" list belongs to the
        user and ITrayNotify::SetPreference is unavailable on this shell. What
        must never happen is adding a second icon — a duplicate plus the ghost
        of a killed process is exactly what shows up as "several icons that
        vanish when the mouse touches them" — so a registered icon that sits in
        the overflow counts as success and is left alone.
        """
        if _ISOLATED_INSTANCE:
            return True
        if not getattr(self.icon, "tray_added", False):
            return False
        hwnd = getattr(self.icon, "_hwnd", None)
        if tray_icon_rect(hwnd, TRAY_ICON_ID, self.icon.guid_text):
            return True
        if tray_icon_is_visible():
            return True
        if not hwnd:
            return False
        try:
            found = lookup_tray_item(hwnd, TRAY_ICON_ID, self.icon.guid_text)
        except Exception:
            logging.debug("tray icon lookup", exc_info=True)
            return False
        if found.get("exact"):
            if not self._overflow_noticed:
                self._overflow_noticed = True
                logging.info("tray icon sits in the overflow area; leaving it alone")
                self._ask_for_permission()
            return True
        # Not registered at all: Explorer restarted, or its slot went away.
        # Refresh the per-executable record so the next Explorer start reads it.
        self._overflow_noticed = False
        remember_tray_icon()
        return False

    def _ask_for_permission(self) -> None:
        """Ask the user, once, to move the icon out of the overflow area.

        Windows owns that list: the app can write the per-executable preference
        but has no API to flip the toggle, so the only path is the Taskbar
        settings page. Ask once and remember it, instead of nagging on every
        start or silently sitting in the overflow.
        """
        if self.settings.get("tray_prompted"):
            return
        self.settings["tray_prompted"] = True
        self.save()
        try:
            accepted = bool(self.host.ask_taskbar_permission())
        except Exception:
            logging.exception("tray authorization dialog")
            return
        if accepted:
            try:
                open_taskbar_settings()
            except OSError:
                logging.exception("open taskbar settings")

    def ensure_visible(self) -> None:
        """Re-add the icon only when Explorer has lost it.

        An icon that is merely sitting in the overflow is left where the user
        put it; the add cycle runs only for a genuinely missing icon: an
        Explorer restart, or the ghost cleanup that follows a forced exit.
        """
        if self.host.closing() or _ISOLATED_INSTANCE:
            return
        if not getattr(self.icon, "tray_added", False):
            if self.no_tray or self.icon.tray_add_failed:
                self.retry_add()
            return
        if self.no_tray:
            self.leave_no_tray()
        if not self.host.panel_hidden():
            return
        if self.pin():
            self._hidden_checks = 0
            return
        self._hidden_checks += 1
        if self._hidden_checks < 2:
            return
        if time.monotonic() - self._readd_at < TRAY_READD_INTERVAL_S:
            return
        self._readd_at = time.monotonic()
        self._hidden_checks = 0
        logging.info("tray icon is not registered; adding it again")
        self._readd("added again")

    def retry_add(self) -> None:
        """Add the icon again after the startup attempt failed."""
        now = time.monotonic()
        if now - self._add_retry_at < TRAY_ADD_RETRY_S:
            return
        self._add_retry_at = now
        self._readd("registered on retry")

    def _readd(self, reason: str) -> None:
        """Delete and add the icon off the Tk thread (the reclaim ladder sleeps)."""

        def work() -> None:
            try:
                self.icon.visible = False
                self.icon.visible = True
            except Exception:
                logging.debug("re-add tray icon", exc_info=True)
                return
            if getattr(self.icon, "tray_added", False):
                logging.info("tray icon %s", reason)
                self.host.ui(self._after_readd)

        threading.Thread(target=work, name="AirRelayTrayReadd", daemon=True).start()

    def _after_readd(self) -> None:
        self.leave_no_tray()
        self.pin()

    # ---------- startup / fallback ----------

    def keep_visible(self, tries: int = 16) -> None:
        if self.host.closing():
            return
        if not getattr(self.icon, "tray_added", False):
            if tries > 0:
                # The stable-GUID reclaim ladder can take ~4 s inside the add.
                self.host.after(400, lambda: self.keep_visible(tries - 1))
            elif not self._add_warned:
                self._add_warned = True
                logging.error("tray icon unavailable; keeping the panel open")
                self.enter_no_tray()
            return
        ok = self.pin()
        if self.host.closing():
            return
        if not ok and tries > 0:
            self.host.after(500, lambda: self.keep_visible(tries - 1))
        if not place_tray_icon_before_system() and tries > 0 and ok:
            self.host.after(500, lambda: self.keep_visible(tries - 1))
        if ok and not self._announced and getattr(self.icon, "_hwnd", None):
            self._announced = True
            try:
                self.icon.notify("Left of the volume and network icons", "AirRelay")
            except Exception:
                logging.exception("tray notify")

    def enter_no_tray(self) -> None:
        """No notification icon means no way back to a hidden popup."""
        if self.no_tray:
            return
        self.no_tray = True
        logging.warning("tray icon missing; panel stays open, exit button shown")
        self.host.enter_no_tray()
        self.host.show_panel()
        self.host.set_status("Tray unavailable · panel stays open")

    def leave_no_tray(self) -> None:
        """The icon came back, so the popup may hide itself again."""
        if not self.no_tray:
            return
        self.no_tray = False
        logging.info("tray icon is back; panel may hide again")
        self.host.leave_no_tray()

    def refresh_status(self) -> None:
        """Keep the settings page honest about where the icon actually is."""
        if _ISOLATED_INSTANCE:
            text = "ISOLATED"
        elif not getattr(self.icon, "tray_added", False):
            text = "Unavailable"
        elif tray_icon_is_visible():
            text = "Taskbar"
        else:
            text = "Overflow"
        self.host.set_tray_status(text)
