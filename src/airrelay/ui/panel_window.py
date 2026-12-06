"""Placing the panel popup and keeping it dismissed when it should be.

A component: it owns the popup's placement state (the watch token, the anchor
and the focus hold) and touches the application only through ``PanelHost``.
The window itself belongs to :class:`airrelay.ui.panel.PanelView`.
"""

from __future__ import annotations

import ctypes
import time
import tkinter as tk
from typing import Protocol

from airrelay.platform_win import work_area
from airrelay.theme import PANEL_H, PANEL_W
from airrelay.tray import _hwnd_int, cursor_pos, tray_anchor


class PanelHost(Protocol):
    """The few facts the controller needs from the application."""

    def closing(self) -> bool: ...
    def no_tray(self) -> bool: ...
    def modal(self) -> int: ...


class PanelController:
    """Show, place and dismiss the device popup."""

    def __init__(self, window, root, host: PanelHost) -> None:
        self.window = window
        self.root = root
        self.host = host
        self.watch = 0
        self.anchor: tuple[int, int] | None = None
        self.hold_until = 0.0

    # ---------- window style ----------

    def _hwnd(self, win) -> int:
        user32 = ctypes.windll.user32
        user32.GetParent.restype = ctypes.c_void_p
        return _hwnd_int(user32.GetParent(win.winfo_id())) or _hwnd_int(win.winfo_id())

    def _make_normal_window(self, win) -> None:
        """Caption plus a taskbar button, so the app stays findable when no tray icon can exist."""
        user32 = ctypes.windll.user32
        hwnd = self._hwnd(win)
        get_long = user32.GetWindowLongPtrW
        set_long = user32.SetWindowLongPtrW
        get_long.restype = ctypes.c_ssize_t
        get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
        set_long.restype = ctypes.c_ssize_t
        set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
        style = get_long(hwnd, -16)  # GWL_STYLE
        style = (style & ~0x80000000 & ~0x00010000 & ~0x00040000) | 0x00C00000 | 0x00080000 | 0x00020000
        set_long(hwnd, -16, style)
        ex = get_long(hwnd, -20)  # GWL_EXSTYLE
        ex = (ex | 0x00040000) & ~0x00000080  # WS_EX_APPWINDOW, not WS_EX_TOOLWINDOW
        set_long(hwnd, -20, ex)
        user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0002 | 0x0001 | 0x0004 | 0x0020)

    def _make_popup(self, win) -> None:
        """Drop the title bar and the taskbar button without giving up activation."""
        user32 = ctypes.windll.user32
        hwnd = self._hwnd(win)
        get_long = user32.GetWindowLongPtrW
        set_long = user32.SetWindowLongPtrW
        get_long.restype = ctypes.c_ssize_t
        get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
        set_long.restype = ctypes.c_ssize_t
        set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
        style = get_long(hwnd, -16)  # GWL_STYLE
        style = (style & ~0x00C00000 & ~0x00040000) | 0x80000000  # no caption/frame, WS_POPUP
        set_long(hwnd, -16, style)
        ex = get_long(hwnd, -20)  # GWL_EXSTYLE
        ex = (ex | 0x00000080) & ~0x00040000  # WS_EX_TOOLWINDOW, not WS_EX_APPWINDOW
        set_long(hwnd, -20, ex)
        user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0002 | 0x0001 | 0x0004 | 0x0020)

    def _claim_foreground(self, win) -> None:
        user32 = ctypes.windll.user32
        hwnd = self._hwnd(win)
        foreground = user32.GetForegroundWindow()
        our_thread = user32.GetWindowThreadProcessId(hwnd, None)
        fg_thread = user32.GetWindowThreadProcessId(foreground, None)
        attached = bool(foreground and fg_thread and fg_thread != our_thread
                        and user32.AttachThreadInput(fg_thread, our_thread, True))
        user32.SetForegroundWindow(hwnd)
        user32.BringWindowToTop(hwnd)
        if attached:
            user32.AttachThreadInput(fg_thread, our_thread, False)
        win.focus_force()

    # ---------- placement ----------

    def _place_if_shown(self, token: int) -> None:
        if token != self.watch or self.host.closing() or self.window.state() == "withdrawn":
            return
        self._place()

    def _place(self) -> None:
        # Pin the popup to PANEL_W x PANEL_H: matching min/max sizes keep Tk from growing it to
        # the content request, which used to leave every 16 px inset uneven.
        scale = self.window._get_window_scaling()
        width = max(1, int(round(PANEL_W * scale)))
        height = max(1, int(round(PANEL_H * scale)))
        left, top, right, bottom = work_area(self.anchor)
        anchor = self.anchor
        if anchor is None:
            x = max(left, right - width - 12)
            y = max(top, bottom - height - 12)
        else:
            # The tray can be on any edge (this machine uses a vertical taskbar on
            # the left), so place the popup beside the click point instead of
            # assuming the classic bottom-right corner.
            ax, ay = anchor
            if ax < (left + right) // 2:
                x = ax + 16
            else:
                x = ax - width - 16
            if ay > (top + bottom) // 2:
                y = ay - height - 12
            else:
                y = ay + 12
            x = max(left + 8, min(x, right - width - 8))
            y = max(top + 8, min(y, bottom - height - 8))
        tk.Toplevel.wm_minsize(self.window, width, height)
        tk.Toplevel.wm_maxsize(self.window, width, height)
        tk.Toplevel.wm_geometry(self.window, f"{width}x{height}+{x}+{y}")

    @staticmethod
    def center_on_work_area(win) -> None:
        win.update_idletasks()
        width, height = win.winfo_width(), win.winfo_height()
        left, top, right, bottom = work_area()
        x = left + max(0, (right - left - width) // 2)
        y = top + max(0, (bottom - top - height) // 2)
        tk.Toplevel.wm_geometry(win, f"+{x}+{y}")

    # ---------- visibility ----------

    def show(self, anchor: tuple[int, int] | None = None) -> None:
        self.anchor = anchor or tray_anchor()
        self.watch += 1
        token = self.watch
        # A real (but captionless) tool window can take focus. overrideredirect cannot,
        # so Windows never reports that the popup lost focus.
        # Place while still hidden. The first time the window is shown, winfo
        # size is still 1px, which used to park it away from the tray.
        self.window.update_idletasks()
        if self.host.no_tray():
            self._make_normal_window(self.window)
        else:
            self._make_popup(self.window)
        self._place()
        self.window.deiconify()
        self.window.lift()
        self.window.attributes("-topmost", True)
        self.window.update_idletasks()
        self._place()
        self._claim_foreground(self.window)
        self.root.after(120, lambda t=token: self._place_if_shown(t))
        self.hold_until = time.monotonic() + 2.0
        self.root.after(50, lambda: self.watch_focus(token))

    def toggle(self) -> None:
        if self.window.state() == "withdrawn" or not self._is_foreground():
            self.show(anchor=cursor_pos())
        else:
            self.window.withdraw()

    def on_escape(self) -> None:
        if not self.host.no_tray():
            self.window.withdraw()

    def on_deactivate(self, _event=None) -> None:
        self.root.after(60, self._hide_if_inactive)

    def _is_foreground(self) -> bool:
        foreground = _hwnd_int(ctypes.windll.user32.GetForegroundWindow())
        return foreground in (self._hwnd(self.window), _hwnd_int(self.window.winfo_id()))

    def _hide_if_inactive(self) -> None:
        if self.host.closing() or self.host.modal() or self.host.no_tray():
            return
        if self.window.state() == "withdrawn":
            return
        if time.monotonic() < self.hold_until:
            return
        if not self._is_foreground():
            self.window.withdraw()

    def watch_focus(self, token: int) -> None:
        if token != self.watch or self.host.closing() or self.host.no_tray():
            return
        if self.window.state() == "withdrawn":
            return
        foreground = self._is_foreground()
        if time.monotonic() < self.hold_until:
            self.root.after(80, lambda: self.watch_focus(token))
            return
        if not foreground and not self.host.modal():
            self.window.withdraw()
            return
        self.root.after(80, lambda: self.watch_focus(token))
