"""Tray icon rendering and Windows notification-area integration."""

from __future__ import annotations

import codecs
import ctypes
import logging
import os
import sys
import threading
import time
import winreg
from ctypes import wintypes
from pathlib import Path

import pystray
from PIL import Image, ImageDraw

from airrelay import APP_NAME
from airrelay.config import log_dir

_ISOLATED_INSTANCE = bool(os.environ.get("AIRRELAY_INSTANCE_SUFFIX", "").strip())

# 14x14 dot-matrix AirPlay mark. "#" = glyph, "." = tile, " " = transparent (clipped corners).
ICON_GRID = (
    " ............ ",
    "..............",
    "..##########..",
    "..#........#..",
    "..#........#..",
    "..#........#..",
    "..#........#..",
    "..###.##.###..",
    ".....####.....",
    "....######....",
    "...########...",
    "..##########..",
    "..............",
    " ............ ",
)
ICO_SIZES = (16, 20, 24, 28, 32, 40, 48, 56, 64, 96, 128, 256)


def make_app_icon(active: bool, size: int = 64) -> Image.Image:
    """Render the 14x14 dot-matrix design filling the requested square.

    The old integer cell size wasted the icon slot at 20/24/28 px: a 14 px tile
    sat in the middle of a 24 px canvas, so the tray glyph looked much smaller
    than every other icon. Map the grid to the full size instead; at tray sizes
    the 1-2 px dots are still read as a dot-matrix tile. The 1 px gutter only
    makes sense once a cell is at least 4 px.
    """
    tile, glyph = ((255, 90, 31, 255), (11, 11, 10, 255)) if active else ((40, 39, 36, 255), (232, 229, 218, 255))
    grid = len(ICON_GRID)
    cell = size / grid
    gap = 1 if cell >= 4 else 0
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for y, row in enumerate(ICON_GRID):
        for x, ch in enumerate(row):
            if ch == " ":
                continue
            x0 = int(round(x * cell))
            y0 = int(round(y * cell))
            x1 = max(x0, int(round((x + 1) * cell)) - 1)
            y1 = max(y0, int(round((y + 1) * cell)) - 1)
            d.rectangle((x0, y0, x1, y1), fill=tile)
            if ch == "#":
                d.rectangle((x0, y0, max(x0, x1 - gap), max(y0, y1 - gap)), fill=glyph)
    return img


def write_icon_file(active: bool) -> str:
    """Multi-size .ico where every size is drawn natively, so Windows never has to rescale."""
    # gettempdir() falls back to the current directory when the temp path is not writable, which
    # used to drop these two files into the project root. Keep them with the other runtime scratch.
    folder = log_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"airrelay_{'live' if active else 'idle'}.ico"
    frames = [make_app_icon(active, s) for s in ICO_SIZES]
    frames[-1].save(path, format="ICO", sizes=[(s, s) for s in ICO_SIZES], append_images=frames[:-1])
    return str(path)


def _win_guid(text: str) -> GUID:
    import uuid

    value = GUID()
    ctypes.memmove(ctypes.byref(value), uuid.UUID(text).bytes_le, ctypes.sizeof(value))
    return value


class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort), ("Data3", ctypes.c_ushort),
                ("Data4", ctypes.c_ubyte * 8)]


class NOTIFYITEM(ctypes.Structure):
    """Explorer's notification-area record. dwPreference 2 means always show."""

    _fields_ = [
        ("exe_name", ctypes.c_wchar_p), ("tip", ctypes.c_wchar_p),
        ("icon", ctypes.c_void_p), ("hwnd", ctypes.c_void_p),
        ("preference", ctypes.c_uint32), ("id", ctypes.c_uint32), ("guid", GUID),
    ]


def _hwnd_int(handle) -> int:
    if handle is None:
        return 0
    value = getattr(handle, "value", handle)
    return int(value or 0)


def cursor_pos() -> tuple[int, int] | None:
    """Physical screen point of the tray click (the popup anchors next to it)."""
    try:
        point = wintypes.POINT()
        if not ctypes.windll.user32.GetCursorPos(ctypes.byref(point)):
            return None
        return int(point.x), int(point.y)
    except Exception:
        return None


def tray_anchor() -> tuple[int, int] | None:
    """Center of the notification area, for openings without a tray click."""
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        user32.FindWindowW.restype = ctypes.c_void_p
        user32.FindWindowExW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p]
        user32.FindWindowExW.restype = ctypes.c_void_p
        user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.RECT)]
        tray = user32.FindWindowW("Shell_TrayWnd", None)
        if not tray:
            return None
        notify = user32.FindWindowExW(tray, None, "TrayNotifyWnd", None) or tray
        rect = wintypes.RECT()
        if not user32.GetWindowRect(notify, ctypes.byref(rect)):
            return None
        if rect.right <= rect.left or rect.bottom <= rect.top:
            return None
        return (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2
    except Exception:
        return None


# pystray passes hID, which is not a field of NOTIFYICONDATAW, so Windows records uID 0.
# A zero id is treated as a temporary icon: shown at first, then swept into the overflow.
TRAY_ICON_ID = 0xA17E
_TRAY_GUID_SEED = "AirRelay.Tray.v3"


def _tray_guid_from_seed(seed: str) -> str:
    import uuid

    return "{" + str(uuid.uuid5(uuid.NAMESPACE_URL, seed)).upper() + "}"


# One identity for the app, not for its version folder. Windows stores "always
# show" per tray GUID, so a path-derived GUID made every upgrade look like a new
# icon. v3 is deliberately new: the 1.0.2 GUID may still be held by a stale
# Explorer registration after an upgrade.
STABLE_TRAY_GUID = _tray_guid_from_seed(_TRAY_GUID_SEED)


def _tray_guid_text() -> str:
    """Keep one stable tray identity across builds; isolate only smoke instances."""
    if not _ISOLATED_INSTANCE:
        return STABLE_TRAY_GUID
    suffix = os.environ.get("AIRRELAY_INSTANCE_SUFFIX", "").strip() or "unknown"
    return _tray_guid_from_seed(f"{_TRAY_GUID_SEED}.isolated.{suffix}")


def _fallback_tray_guid_text() -> str:
    """A per-executable identity for the case where the stable GUID is taken.

    It must not include the pid: Windows remembers the "always show" slot per
    GUID, so a per-process GUID sent the icon back to the overflow on every
    launch, which is what made it look like the icon "sometimes disappears".
    """
    target = str(Path(sys.executable).resolve()).casefold()
    return _tray_guid_from_seed(f"{_TRAY_GUID_SEED}.conflict.{target}")


TRAY_GUID_TEXT = _tray_guid_text()
WINDOW_TRAY_IDENTITY = "{00000000-0000-0000-0000-000000000000}"


def _notify_guid(guid_text: str):
    import uuid

    from pystray._util import win32

    guid = win32.NOTIFYICONDATAW.GUID()
    ctypes.memmove(ctypes.byref(guid), uuid.UUID(guid_text).bytes_le, ctypes.sizeof(guid))
    return guid


def _pin_promoted_guid(guid_text: str = TRAY_GUID_TEXT) -> None:
    """Ask Explorer to keep this GUID on the visible tray across logons."""
    if _ISOLATED_INSTANCE:
        return
    encoded = codecs.encode(guid_text, "rot_13")
    path = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\TrayNotify"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
            try:
                current, _ = winreg.QueryValueEx(key, "PromotedIconCache")
            except FileNotFoundError:
                current = ""
            parts = [part for part in str(current).split(",") if part]
            if encoded not in parts:
                parts.append(encoded)
                winreg.SetValueEx(key, "PromotedIconCache", 0, winreg.REG_SZ, ",".join(parts))
    except OSError:
        logging.info("could not record tray icon promotion")


_TRAY_ICON_HEADER = 20
_TRAY_ICON_RECORD = 1640
_TRAY_ICON_FLAG = 528
_TRAY_ICON_TIP = 536
_TRAY_ICON_GUID = 1068


def _decode_rot13_utf16(raw: bytes) -> str:
    chars = []
    for i in range(0, len(raw) - 1, 2):
        if raw[i] == 0 and raw[i + 1] == 0:
            break
        if raw[i + 1] != 0 or not 32 <= raw[i] < 127:
            break
        chars.append(chr(raw[i]))
    return codecs.decode("".join(chars), "rot_13")


def _encode_rot13_utf16(text: str) -> bytes:
    return codecs.encode(text, "rot_13").encode("utf-16-le") + b"\0\0"


def _set_record_text(record: bytearray, offset: int, size: int, text: str) -> None:
    encoded = _encode_rot13_utf16(text)[:size]
    record[offset:offset + size] = b"\0" * size
    record[offset:offset + len(encoded)] = encoded


def _ensure_tray_record(blob: bytes, exe: str, guid_text: str) -> bytes:
    """Return IconStreams with this executable recorded as "always show".

    Explorer keys the notification icon on both the executable and the GUID.
    The old version of this function appended a record for every install path
    and left the previous ones in place, all claiming the same GUID: after a
    dozen upgrades the blob held ~25 conflicting claims on one GUID, and
    Explorer started refusing the icon with ERROR_ACCESS_DENIED. Keep exactly
    one record for this executable and this GUID, and drop the stale claims on
    either of them.
    """
    import uuid

    data = bytearray(blob)
    if (len(data) < _TRAY_ICON_HEADER
            or (len(data) - _TRAY_ICON_HEADER) % _TRAY_ICON_RECORD):
        return bytes(data)
    count = (len(data) - _TRAY_ICON_HEADER) // _TRAY_ICON_RECORD
    marker = codecs.encode("AirRelay", "rot_13").encode("utf-16-le")
    wanted = exe.casefold()
    guid_bytes = uuid.UUID(guid_text).bytes_le

    kept: list[bytearray] = []
    ours: bytearray | None = None
    template: bytearray | None = None
    for index in range(count):
        base = _TRAY_ICON_HEADER + index * _TRAY_ICON_RECORD
        record = bytearray(data[base:base + _TRAY_ICON_RECORD])
        if marker not in record:
            kept.append(record)
            continue
        path = _decode_rot13_utf16(bytes(record[:_TRAY_ICON_FLAG])).casefold()
        record_guid = record[_TRAY_ICON_GUID:_TRAY_ICON_GUID + 16]
        if not any(record_guid):
            # Keep the user's placement for the window-ID fallback.
            kept.append(record)
            continue
        same_guid = record_guid == guid_bytes
        if path == wanted and same_guid:
            if ours is None:
                ours = record
            continue
        if path == wanted or same_guid:
            if template is None or record[_TRAY_ICON_FLAG] == 2:
                template = record
            continue
        kept.append(record)

    if ours is None:
        if template is None:
            return bytes(data)
        ours = bytearray(template)
        _set_record_text(ours, 0, _TRAY_ICON_FLAG, exe)
        _set_record_text(ours, _TRAY_ICON_TIP, _TRAY_ICON_GUID - _TRAY_ICON_TIP, APP_NAME)
    ours[_TRAY_ICON_FLAG:_TRAY_ICON_FLAG + 4] = (2).to_bytes(4, "little")
    ours[_TRAY_ICON_GUID:_TRAY_ICON_GUID + 16] = guid_bytes
    kept.append(ours)

    header = bytearray(data[:_TRAY_ICON_HEADER])
    header[12:16] = len(kept).to_bytes(4, "little")
    return bytes(header) + b"".join(bytes(record) for record in kept)


# Explorer writes Program Files executables as their known-folder GUID, so a
# literal "C:\Program Files\..." string never matches the record it keeps for
# the icon. An installed build therefore lost its "always show" choice.
FOLDER_PROGRAM_FILES = "{6D809377-6AF0-444B-8957-A3773F02200E}"
FOLDER_PROGRAM_FILES_X86 = "{7C5A40EF-A0FB-4BFC-874A-C0F2E0B9FA8E}"


def _explorer_exe_name(path: str) -> str:
    """Normalize an executable path the way Explorer stores it."""
    text = str(Path(path).resolve())
    for variable, folder in (
        ("ProgramFiles(x86)", FOLDER_PROGRAM_FILES_X86),
        ("ProgramFiles", FOLDER_PROGRAM_FILES),
    ):
        base = os.environ.get(variable, "")
        if base and text.casefold().startswith(base.casefold() + "\\"):
            return folder + text[len(base):]
    return text


def remember_tray_icon(exe: str | None = None) -> None:
    """Mark this program's notification icon as always show, creating its record.

    Windows stores that choice per executable. A new release path starts with no
    record, so the icon is shown briefly and then swept into the overflow.
    """
    if _ISOLATED_INSTANCE:
        return
    if exe is None:
        if not getattr(sys, "frozen", False):
            return
        exe = _explorer_exe_name(sys.executable)
    key_path = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\TrayNotify"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
            blob, _ = winreg.QueryValueEx(key, "IconStreams")
            updated = _ensure_tray_record(bytes(blob), exe, TRAY_GUID_TEXT)
            if updated != blob:
                winreg.SetValueEx(key, "IconStreams", 0, winreg.REG_BINARY, updated)
                logging.info("AirRelay tray icon set to always show")
    except OSError:
        logging.info("could not update tray icon visibility")
    _pin_promoted_guid()


def _notify_toolbar():
    """The toolbar that holds app icons, left of the clock."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
    user32.FindWindowW.restype = ctypes.c_void_p
    user32.FindWindowExW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p]
    user32.FindWindowExW.restype = ctypes.c_void_p
    tray = user32.FindWindowW("Shell_TrayWnd", None)
    notify = user32.FindWindowExW(tray, None, "TrayNotifyWnd", None)
    pager = user32.FindWindowExW(notify, None, "SysPager", None)
    return user32.FindWindowExW(pager, None, "ToolbarWindow32", None)


def _tray_button_names(toolbar) -> list[str | None]:
    oleacc = ctypes.WinDLL("oleacc", use_last_error=True)
    oleacc.AccessibleObjectFromWindow.argtypes = [
        ctypes.c_void_p, ctypes.c_long, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
    oleacc.AccessibleObjectFromWindow.restype = ctypes.c_long

    class VARIANT(ctypes.Structure):
        _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort),
                    ("r3", ctypes.c_ushort), ("val", ctypes.c_long), ("pad", ctypes.c_long)]

    name_fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, VARIANT, ctypes.POINTER(ctypes.c_wchar_p))
    count_fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_long))
    ptr = ctypes.c_void_p()
    if oleacc.AccessibleObjectFromWindow(toolbar, ctypes.c_long(0xFFFFFFFC).value,
                                          ctypes.byref(_win_guid("618736E0-3C3D-11CF-810C-00AA00389B71")),
                                          ctypes.byref(ptr)):
        return []
    vtbl = ctypes.cast(ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    count = ctypes.c_long()
    ctypes.cast(vtbl[8], count_fn)(ptr, ctypes.byref(count))
    read_name = ctypes.cast(vtbl[10], name_fn)
    names: list[str | None] = []
    for index in range(1, count.value + 1):
        text = ctypes.c_wchar_p()
        if read_name(ptr, VARIANT(vt=3, val=index), ctypes.byref(text)):
            names.append(None)
        else:
            names.append(text.value)
            if text:
                ctypes.windll.oleaut32.SysFreeString(text)
    return names


def _is_system_tray_icon(name: str | None) -> bool:
    if not name:
        return False
    # Explorer supplies localized names for Speakers, Volume, and Network.
    # Keep matching those names on Chinese Windows as well as English Windows.
    system_labels = (
        "speaker", "volume", "internet", "network",
        "\u626c\u58f0\u5668", "\u97f3\u91cf", "\u7f51\u7edc",
    )
    folded = name.casefold()
    return any(label in folded for label in system_labels)


def place_tray_icon_before_system() -> bool:
    """Keep AirRelay left of the volume and network icons."""
    if _ISOLATED_INSTANCE:
        return True
    toolbar = _notify_toolbar()
    if not toolbar:
        return False
    names = _tray_button_names(toolbar)
    air = next((i for i, name in enumerate(names) if name and name.startswith(APP_NAME)), None)
    system = [i for i, name in enumerate(names) if _is_system_tray_icon(name)]
    if air is None or not system:
        return False
    limit = min(system)
    if air < limit:
        return True
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_size_t]
    user32.SendMessageW.restype = ctypes.c_ssize_t
    return bool(user32.SendMessageW(toolbar, 0x0452, air, limit))  # TB_MOVEBUTTON


def tray_icon_is_visible() -> bool:
    """Whether Explorer currently lists AirRelay in the visible notification toolbar."""
    if _ISOLATED_INSTANCE:
        return True
    toolbar = _notify_toolbar()
    if not toolbar:
        return False
    return any(name and name.startswith(APP_NAME) for name in _tray_button_names(toolbar))


class _NotifyIconIdentifier(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("hWnd", ctypes.c_void_p),
        ("uID", ctypes.c_uint),
        ("guidItem", GUID),
    ]


def tray_icon_rect(hwnd, icon_id: int, guid_text: str) -> tuple[int, int, int, int] | None:
    """Screen rectangle of a live notification icon, or None if it is hidden.

    Works with vertical and horizontal taskbars, unlike walking the toolbar's
    accessible names (which returns nothing on this machine).
    """
    if not hwnd:
        return None
    try:
        import uuid

        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.Shell_NotifyIconGetRect.argtypes = [
            ctypes.POINTER(_NotifyIconIdentifier), ctypes.POINTER(wintypes.RECT)
        ]
        shell32.Shell_NotifyIconGetRect.restype = ctypes.c_long
        ident = _NotifyIconIdentifier()
        ident.cbSize = ctypes.sizeof(_NotifyIconIdentifier)
        ident.hWnd = _hwnd_int(hwnd)
        ident.uID = icon_id & 0xFFFFFFFF
        ctypes.memmove(ctypes.byref(ident.guidItem), uuid.UUID(guid_text).bytes_le,
                       ctypes.sizeof(GUID))
        rect = wintypes.RECT()
        if shell32.Shell_NotifyIconGetRect(ctypes.byref(ident), ctypes.byref(rect)) != 0:
            return None
        return rect.left, rect.top, rect.right, rect.bottom
    except Exception:
        logging.debug("tray icon rect", exc_info=True)
        return None


IID_UNKNOWN = _win_guid("00000000-0000-0000-C000-000000000046")
IID_TRAY = _win_guid("D133CE13-3537-48BA-93A7-AFCD5D2053B4")
IID_CALLBACK = _win_guid("D782CCBA-AFB0-43F1-94DB-FDA3779EACCB")
CLSID_TRAY_NOTIFY = _win_guid("25DEAD04-1EAC-4911-9E3A-AD0A4AB560FD")


def _same_guid(left, right) -> bool:
    return (left.Data1 == right.Data1 and left.Data2 == right.Data2
            and left.Data3 == right.Data3 and bytes(left.Data4) == bytes(right.Data4))


class _TrayQuery:
    """One reusable ITrayNotify callback per tray GUID.

    Explorer may call the callback after Unregister returns, so the ctypes
    trampolines must outlive the call. Building a fresh set for every lookup
    (the icon is inspected twice a minute, forever) leaked them for the life of
    the process; they are built once and pointed at the current query instead.
    """

    def __init__(self, guid_text: str) -> None:
        self.guid = _win_guid(guid_text)
        self.hwnd = 0
        self.icon_id = 0
        self.result: dict = {}
        self.lock = threading.Lock()

        query_type = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))
        count_type = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
        notify_type = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(NOTIFYITEM))

        def query_interface(_this, riid, out):
            target = riid.contents
            if _same_guid(target, IID_UNKNOWN) or _same_guid(target, IID_CALLBACK):
                out[0] = _this
                return 0
            out[0] = None
            return ctypes.c_long(0x80004002).value

        def add_ref(_this):
            return 1

        def release(_this):
            return 1

        def notify(_this, _event, item_ptr):
            item = item_ptr.contents
            hwnd = _hwnd_int(item.hwnd)
            same_icon = bool(
                hwnd
                and hwnd == self.hwnd
                and (_same_guid(item.guid, self.guid) or item.id == self.icon_id)
            )
            if not same_icon:
                return 0
            self.result.update(
                exact=True,
                preference=item.preference,
                tip=item.tip or "",
                hwnd=hwnd,
                id=item.id,
                exe=item.exe_name,
                ptr=ctypes.cast(item_ptr, ctypes.c_void_p).value,
            )
            return 0

        class INotificationCBVtbl(ctypes.Structure):
            _fields_ = [("QueryInterface", query_type), ("AddRef", count_type),
                        ("Release", count_type), ("Notify", notify_type)]

        class Callback(ctypes.Structure):
            _fields_ = [("lpVtbl", ctypes.POINTER(INotificationCBVtbl))]

        # Kept on the instance: dropping these frees code Explorer may still call.
        self.held = (
            query_type(query_interface),
            count_type(add_ref),
            count_type(release),
            notify_type(notify),
        )
        self.vtbl = INotificationCBVtbl(*self.held)
        self.callback = Callback(ctypes.pointer(self.vtbl))


_TRAY_QUERIES: dict[str, _TrayQuery] = {}
_TRAY_QUERIES_LOCK = threading.Lock()


def _tray_query(guid_text: str) -> _TrayQuery:
    with _TRAY_QUERIES_LOCK:
        session = _TRAY_QUERIES.get(guid_text)
        if session is None:
            session = _TrayQuery(guid_text)
            _TRAY_QUERIES[guid_text] = session
        return session


def lookup_tray_item(hwnd, icon_id: int, guid_text: str = TRAY_GUID_TEXT) -> dict:
    """Ask Explorer about one of our notification icons.

    Returns an empty dict when Explorer does not know the icon at all; otherwise
    at least ``exact`` plus the current ``preference`` (2 = always show, 1 = the
    user chose "always hide", 0 = still at the overflow policy's mercy).
    """
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    # pystray patches ctypes.windll.ole32.CoCreateInstance.argtypes with its own
    # GUID type, so the cached DLL object rejects our struct ("expected
    # LP__ShellGuid"). A private WinDLL instance has clean prototypes.
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(GUID), ctypes.c_void_p, ctypes.c_uint,
        ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = ctypes.c_long
    hr = ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    if hr not in (0, 1, -2147417850):  # S_OK, S_FALSE, RPC_E_CHANGED_MODE
        return {}

    session = _tray_query(guid_text)
    with session.lock:
        session.hwnd = _hwnd_int(hwnd)
        session.icon_id = icon_id & 0xFFFFFFFF
        session.result = {}

        unknown = ctypes.c_void_p()
        # TrayNotify lives in explorer.exe. CLSCTX_INPROC_SERVER (1) is not registered here.
        created = ole32.CoCreateInstance(
            ctypes.byref(CLSID_TRAY_NOTIFY), None, 4, ctypes.byref(IID_UNKNOWN), ctypes.byref(unknown))
        if created:
            return {}

        query_type = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))
        count_type = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)

        class IUnknownVtbl(ctypes.Structure):
            _fields_ = [("QueryInterface", query_type), ("AddRef", count_type), ("Release", count_type)]

        unk_vt = ctypes.cast(unknown, ctypes.POINTER(ctypes.POINTER(IUnknownVtbl))).contents.contents
        tray = ctypes.c_void_p()
        if unk_vt.QueryInterface(unknown, ctypes.byref(IID_TRAY), ctypes.byref(tray)):
            unk_vt.Release(unknown)
            return {}

        class ITrayVtbl(ctypes.Structure):
            _fields_ = [
                ("QueryInterface", query_type), ("AddRef", count_type), ("Release", count_type),
                ("RegisterCallback", ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong))),
                ("UnregisterCallback", ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong))),
                ("SetPreference", ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(NOTIFYITEM))),
                ("EnableAutoTray", ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int)),
                ("DoAction", ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int)),
            ]

        tray_vt = ctypes.cast(tray, ctypes.POINTER(ctypes.POINTER(ITrayVtbl))).contents.contents
        callback_id = ctypes.c_ulong(0)
        callback_hr = tray_vt.RegisterCallback(
            tray, ctypes.byref(session.callback), ctypes.byref(callback_id))
        tray_vt.UnregisterCallback(tray, ctypes.byref(callback_id))
        if callback_hr:
            logging.debug("tray icon callback unavailable (%s)", hex(callback_hr & 0xFFFFFFFF))
        tray_vt.Release(tray)
        unk_vt.Release(unknown)
        return session.result


def promote_tray_icon(hwnd, icon_id: int, guid_text: str = TRAY_GUID_TEXT, persist: bool = True) -> bool:
    """True when Explorer already keeps this icon on the taskbar.

    There is no supported way to force it: ITrayNotify::SetPreference
    access-violates on the record Explorer passes to the callback and returns
    ERROR_NOT_FOUND for a constructed one, so the icon stays where Windows put
    it until the user turns it on in Taskbar settings. Preference 1 is the
    user's explicit "always hide" and is never overridden.
    """
    found = lookup_tray_item(hwnd, icon_id, guid_text)
    promoted = bool(found.get("exact")) and found.get("preference") == 2
    if promoted and not getattr(promote_tray_icon, "logged", False):
        promote_tray_icon.logged = True
        logging.info("tray icon pinned visible")
        if persist and guid_text == STABLE_TRAY_GUID:
            _pin_promoted_guid(guid_text)
    return promoted


_FILTER_PATCHED = False


def _tolerate_message_filter() -> None:
    """Keep the tray alive when Windows refuses the WM_TASKBARCREATED opt-in.

    pystray calls ChangeWindowMessageFilterEx with escalated privileges; on this machine that
    returns WinError 5, which aborted the whole icon and left the app with no tray at all. The
    filter only matters for surviving an explorer restart, so a failure must not be fatal.
    """
    global _FILTER_PATCHED
    if _FILTER_PATCHED:
        return
    from pystray._util import win32

    original = win32.ChangeWindowMessageFilterEx

    def tolerant(hwnd, msg, action, param=None):
        try:
            return original(hwnd, msg, action, param)
        except OSError:
            logging.getLogger(__name__).info("tray message filter unavailable; continuing without it")
            return False

    win32.ChangeWindowMessageFilterEx = tolerant
    _FILTER_PATCHED = True


class TrayIcon(pystray.Icon):
    """pystray re-encodes the PIL image into an .ico (resampling it). Load our crisp file instead,
    at the exact small-icon size for the current DPI."""

    ico_file: str | None = None
    _hwnd: int = 0

    def __init__(self, *args, **kwargs) -> None:
        _tolerate_message_filter()
        super().__init__(*args, **kwargs)
        self.guid_text = TRAY_GUID_TEXT
        self.using_fallback_guid = False
        self.tray_added = False
        self.tray_add_failed = False

    def clear_other_identity(self) -> None:
        """Drop the identity we are not using, so a ghost cannot become an icon.

        A killed process never sends NIM_DELETE, so Explorer keeps its icon as
        a ghost that only vanishes when the cursor passes over it — one of the
        "several icons appear, gone on hover" symptoms. Whichever identity this
        run did not take is a leftover duplicate; deleting it here removes it
        without touching the icon we just added. Explorer may refuse while its
        stale record is still held, in which case the hover cleans it up.
        """
        from pystray._util import win32

        if self.guid_text == WINDOW_TRAY_IDENTITY:
            # Both GUIDs have already failed. The window identity is unique
            # to this instance and cannot inherit a dead window's slot.
            return
        other = TRAY_GUID_TEXT if self.using_fallback_guid else _fallback_tray_guid_text()
        if other != self.guid_text:
            self._shell_notify(win32.NIM_DELETE, 0, other)

    def _assert_icon_handle(self):
        if self._icon_handle or not self.ico_file:
            # pystray ships no type information, so pyright sees the base class
            # as object here.
            return super()._assert_icon_handle()  # pyright: ignore[reportAttributeAccessIssue]
        from pystray._util import win32

        # SM_CXSMICON from GetSystemMetrics is the system-DPI metric. In a
        # per-monitor DPI-aware process on a 175% taskbar the tray actually uses
        # 28-32 px; loading the 16 px frame makes the icon look tiny. Ask for
        # the size at this window's DPI, with a plain fallback.
        size = 16
        try:
            user32 = ctypes.windll.user32
            user32.GetDpiForWindow.argtypes = [ctypes.c_void_p]
            user32.GetDpiForWindow.restype = ctypes.c_uint
            user32.GetSystemMetricsForDpi.argtypes = [ctypes.c_int, ctypes.c_uint]
            user32.GetSystemMetricsForDpi.restype = ctypes.c_int
            dpi = user32.GetDpiForWindow(self._hwnd) if self._hwnd else 0
            if dpi:
                size = user32.GetSystemMetricsForDpi(49, dpi)  # SM_CXSMICON
            if not dpi or size <= 0:
                size = user32.GetSystemMetrics(49)
        except Exception:
            size = ctypes.windll.user32.GetSystemMetrics(49)
        size = max(16, int(size or 16))
        self._icon_handle = win32.LoadImage(None, self.ico_file, win32.IMAGE_ICON, size, size,
                                            win32.LR_LOADFROMFILE)

    def _icon_is_registered(self) -> bool:
        try:
            found = lookup_tray_item(self._hwnd, TRAY_ICON_ID, self.guid_text)
        except Exception:
            logging.debug("tray icon verification", exc_info=True)
            return False
        return bool(found.get("exact"))

    def set_state(self, active: bool) -> None:
        self.ico_file = write_icon_file(active)
        self.icon = make_app_icon(active)  # setter triggers a reload through _assert_icon_handle

    def _shell_notify(self, code, flags, guid_text: str, **kwargs) -> bool:
        from pystray._util import win32

        identity = {}
        if guid_text != WINDOW_TRAY_IDENTITY:
            flags |= win32.NIF_GUID
            identity["guidItem"] = _notify_guid(guid_text)
        ok = bool(win32.Shell_NotifyIcon(code, win32.NOTIFYICONDATAW(
            cbSize=ctypes.sizeof(win32.NOTIFYICONDATAW),
            hWnd=self._hwnd,
            uID=TRAY_ICON_ID,
            uFlags=flags,
            **identity,
            **kwargs,
        )))
        if not ok:
            # FALSE covers a duplicate GUID, a dead window handle and an icon
            # that failed to load; without the error code every one of those
            # looks the same in the log.
            logging.info(
                "Shell_NotifyIcon(%s) failed: %s (hwnd=%s, guid=%s)",
                code,
                ctypes.windll.kernel32.GetLastError(),
                self._hwnd,
                guid_text,
            )
        return ok

    def _message(self, code, flags, **kwargs) -> bool:
        """Identify the icon with a fixed id and GUID.

        pystray's hID keyword is ignored by ctypes, so every icon was registered as uID 0.
        Windows shows that as a new icon, then hides it once it has been idle.
        """
        from pystray._util import win32

        if code == win32.NIM_ADD:
            self.tray_add_failed = False
            added = self._shell_notify(code, flags, self.guid_text, **kwargs)
            # A previous process can leave the stable GUID registered even
            # though its window is gone. Explorer only purges dead icons on its
            # own schedule, so a quick restart (an upgrade) needs a few tries.
            for delay in (0.25, 0.5, 1.0, 2.0):
                if added or self.using_fallback_guid:
                    break
                logging.info("reclaiming stale tray icon identity")
                self._shell_notify(win32.NIM_DELETE, 0, self.guid_text)
                time.sleep(delay)
                added = self._shell_notify(code, flags, self.guid_text, **kwargs)
            if not added and not self.using_fallback_guid:
                fallback = _fallback_tray_guid_text()
                if fallback != self.guid_text:
                    logging.warning("stable tray icon identity is unavailable; trying the executable fallback")
                    self.guid_text = fallback
                    self.using_fallback_guid = True
                    added = self._shell_notify(code, flags, self.guid_text, **kwargs)
            if not added:
                # Shell_NotifyIcon also returns FALSE when Explorer already
                # holds a registration for this GUID (a leftover from a killed
                # process, or the one it just refreshed) even though the icon is
                # live. Ask Explorer before declaring failure: a false negative
                # here drops the app into no-tray mode for the whole session.
                added = self._icon_is_registered()
            if not added and self.guid_text != WINDOW_TRAY_IDENTITY:
                # Explorer can reject GUID registrations with access denied.
                # The supported HWND/uID identity still gives the app a tray
                # entry on shells where GUID registration is unavailable.
                added = self._shell_notify(code, flags, WINDOW_TRAY_IDENTITY, **kwargs)
                if added:
                    self.guid_text = WINDOW_TRAY_IDENTITY
                    logging.info("tray icon registered by window and icon ID")
            self.tray_added = bool(added)
            self.tray_add_failed = not self.tray_added
            if self.tray_added:
                self.clear_other_identity()
            else:
                logging.error("tray icon could not be registered")
            return self.tray_added

        result = self._shell_notify(code, flags, self.guid_text, **kwargs)
        if code == win32.NIM_DELETE and result:
            self.tray_added = False
        return result
