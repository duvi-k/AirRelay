"""Settings window with an in-client caption and native Windows sizing."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

import customtkinter as ctk

_subclass_proc = ctypes.WINFUNCTYPE(
    wintypes.LPARAM, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
    ctypes.c_size_t, ctypes.c_size_t,
)
_controls = ctypes.windll.comctl32
_controls.DefSubclassProc.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_controls.DefSubclassProc.restype = wintypes.LPARAM
_controls.SetWindowSubclass.argtypes = (wintypes.HWND, _subclass_proc, ctypes.c_size_t, ctypes.c_size_t)
_controls.RemoveWindowSubclass.argtypes = (wintypes.HWND, _subclass_proc, ctypes.c_size_t)


class _WindowPos(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND), ("insert_after", wintypes.HWND),
        ("x", ctypes.c_int), ("y", ctypes.c_int), ("cx", ctypes.c_int), ("cy", ctypes.c_int),
        ("flags", wintypes.UINT),
    ]


@_subclass_proc
def _settings_frame(hwnd, message, wparam, lparam, subclass_id, _data):
    if message == 0x0046:  # WM_WINDOWPOSCHANGING
        pos = _WindowPos.from_address(lparam)
        if not pos.flags & 0x0023:  # SWP_FRAMECHANGED | SWP_NOMOVE | SWP_NOSIZE
            # A caption drag can repeat the current outer size. Letting Tk negotiate that
            # size again widens the custom frame on each move and repaints all its children.
            rect = wintypes.RECT()
            if ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                if (pos.cx, pos.cy) == (rect.right - rect.left, rect.bottom - rect.top):
                    pos.flags |= 0x0001  # SWP_NOSIZE
    # The native resize frame shares its top edge with our client-drawn title.
    # Windows can paint over it on both focus changes and standalone frame repaints.
    if message in (0x0085, 0x0086) and not ctypes.windll.user32.IsIconic(hwnd):
        if message == 0x0085:  # WM_NCPAINT
            return 0
        return _controls.DefSubclassProc(hwnd, message, wparam, -1)  # WM_NCACTIVATE, skip repaint
    if message == 0x0083 and not ctypes.windll.user32.IsZoomed(hwnd):  # WM_NCCALCSIZE
        # Windows 10 paints the top of a captionless WS_THICKFRAME white.
        # Extend the client to the top edge and keep native sizing on the sides and bottom.
        rect = wintypes.RECT.from_address(lparam)
        top = rect.top
        _controls.DefSubclassProc(hwnd, message, wparam, lparam)
        rect.top = top
        return 0
    if message == 0x0082:  # WM_NCDESTROY
        _controls.RemoveWindowSubclass(hwnd, _settings_frame, subclass_id)
    return _controls.DefSubclassProc(hwnd, message, wparam, lparam)


class SettingsWindow(ctk.CTkToplevel):
    _deactivate_windows_window_header_manipulation = True

    def deiconify(self) -> None:
        # Apply before mapping so the system caption cannot flash during a reopen.
        self.update_idletasks()
        hwnd = int(self.wm_frame(), 0)
        user32 = ctypes.windll.user32
        style = user32.GetWindowLongW(hwnd, -16)  # GWL_STYLE
        if style & 0x00C00000:  # WS_CAPTION
            client = wintypes.RECT()
            user32.GetClientRect(hwnd, ctypes.byref(client))
            user32.SetWindowLongW(hwnd, -16, style & ~0x00C00000)
            _controls.SetWindowSubclass(hwnd, _settings_frame, 1, 0)
            user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0037)  # FRAMECHANGED, retain size and position
            # Tk sized the wrapper for a native caption. Preserve its requested client dimensions.
            framed, adjusted = wintypes.RECT(), wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(framed))
            user32.GetClientRect(hwnd, ctypes.byref(adjusted))
            width = framed.right - framed.left + client.right - adjusted.right
            height = framed.bottom - framed.top + client.bottom - adjusted.bottom
            user32.SetWindowPos(hwnd, 0, 0, 0, width, height, 0x0016)  # NOMOVE | NOZORDER | NOACTIVATE
        super().deiconify()

    def start_move(self, event) -> None:
        user32 = ctypes.windll.user32
        user32.ReleaseCapture()
        point = (event.x_root & 0xFFFF) | ((event.y_root & 0xFFFF) << 16)
        user32.PostMessageW(int(self.wm_frame(), 0), 0x00A1, 2, point)  # WM_NCLBUTTONDOWN, HTCAPTION

    def toggle_maximize(self, _event=None) -> None:
        self.state("normal" if self.state() == "zoomed" else "zoomed")
