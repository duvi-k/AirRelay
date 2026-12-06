"""Small Windows integration helpers shared by the UI and entry point."""

from __future__ import annotations

import ctypes
import logging
import os
import re
import subprocess
import sys
import threading
import uuid
import winreg
from ctypes import wintypes
from pathlib import Path

from .config import APP_NAME

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_MUTEX_NAME = r"Local\AirRelay.SingleInstance.v1"
_ACTIVATE_EVENT_NAME = r"Local\AirRelay.Activate.v1"
_QUIT_EVENT_NAME = r"Local\AirRelay.Quit.v1"


def _scoped_instance_name(name: str, default: str) -> str:
    """Allow isolated smoke-test instances without colliding with the tray app."""
    if name != default:
        return name
    suffix = re.sub(r"[^A-Za-z0-9_.-]", "-", os.environ.get("AIRRELAY_INSTANCE_SUFFIX", ""))
    return f"{name}.{suffix}" if suffix else name


class SingleInstance:
    """Prevent duplicate streams and let a second launch reveal the tray panel."""

    ERROR_ALREADY_EXISTS = 183
    WAIT_OBJECT_0 = 0
    EVENT_MODIFY_STATE = 0x0002

    def __init__(
        self,
        mutex_name: str = _MUTEX_NAME,
        event_name: str = _ACTIVATE_EVENT_NAME,
        quit_event_name: str = _QUIT_EVENT_NAME,
    ) -> None:
        mutex_name = _scoped_instance_name(mutex_name, _MUTEX_NAME)
        event_name = _scoped_instance_name(event_name, _ACTIVATE_EVENT_NAME)
        quit_event_name = _scoped_instance_name(quit_event_name, _QUIT_EVENT_NAME)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._event_name = event_name
        self._quit_event_name = quit_event_name
        self._kernel32.CreateMutexW.restype = wintypes.HANDLE
        self._kernel32.CreateMutexW.argtypes = [
            ctypes.c_void_p,
            wintypes.BOOL,
            wintypes.LPCWSTR,
        ]
        self._kernel32.CreateEventW.restype = wintypes.HANDLE
        self._kernel32.CreateEventW.argtypes = [
            ctypes.c_void_p,
            wintypes.BOOL,
            wintypes.BOOL,
            wintypes.LPCWSTR,
        ]
        self._kernel32.OpenEventW.restype = wintypes.HANDLE
        self._kernel32.SetEvent.restype = wintypes.BOOL
        self._kernel32.WaitForSingleObject.restype = wintypes.DWORD
        self._kernel32.CloseHandle.restype = wintypes.BOOL

        self._mutex = self._kernel32.CreateMutexW(None, False, mutex_name)
        last_error = ctypes.get_last_error()
        self._already_running = bool(self._mutex) and last_error == self.ERROR_ALREADY_EXISTS
        self._event = None
        self._quit_event = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._quit_thread: threading.Thread | None = None

        if not self._already_running:
            self._event = self._kernel32.CreateEventW(
                None, False, False, event_name
            )
            self._quit_event = self._kernel32.CreateEventW(
                None, False, False, quit_event_name
            )

    @property
    def already_running(self) -> bool:
        return self._already_running

    def activate_existing(self) -> bool:
        """Wake the primary process; it will show the device panel."""
        event = self._kernel32.OpenEventW(
            self.EVENT_MODIFY_STATE, False, self._event_name
        )
        if not event:
            return False
        try:
            return bool(self._kernel32.SetEvent(event))
        finally:
            self._kernel32.CloseHandle(event)

    def request_quit(self) -> bool:
        """Ask the running instance to exit through its normal shutdown path.

        Upgrades use this instead of Stop-Process: a killed process cannot
        unmute the PC, save settings, or remove its tray icon (which is then
        left as a ghost until the cursor passes over it).
        """
        event = self._kernel32.OpenEventW(
            self.EVENT_MODIFY_STATE, False, self._quit_event_name
        )
        if not event:
            return False
        try:
            return bool(self._kernel32.SetEvent(event))
        finally:
            self._kernel32.CloseHandle(event)

    def start_listener(self, callback, quit_callback=None) -> None:
        if self._already_running or not self._event or self._thread is not None:
            return

        def listen(event, handler, name: str) -> None:
            while not self._stop.is_set():
                result = self._kernel32.WaitForSingleObject(event, 250)
                if self._stop.is_set():
                    return
                if result == self.WAIT_OBJECT_0:
                    try:
                        handler()
                    except Exception:
                        logging.exception(name)

        self._thread = threading.Thread(
            target=listen, args=(self._event, callback, "single-instance activation"),
            name="AirRelayActivation", daemon=True)
        self._thread.start()
        if quit_callback is not None and self._quit_event:
            self._quit_thread = threading.Thread(
                target=listen, args=(self._quit_event, quit_callback, "single-instance quit"),
                name="AirRelayQuit", daemon=True)
            self._quit_thread.start()

    def close(self) -> None:
        self._stop.set()
        for thread in (self._thread, self._quit_thread):
            if thread is not None:
                thread.join(timeout=0.6)
        self._thread = None
        self._quit_thread = None
        for handle_name in ("_event", "_quit_event"):
            handle = getattr(self, handle_name)
            if handle:
                self._kernel32.CloseHandle(handle)
                setattr(self, handle_name, None)
        if self._mutex:
            self._kernel32.CloseHandle(self._mutex)
            self._mutex = None


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


MONITOR_DEFAULTTOPRIMARY = 1
MONITOR_DEFAULTTONEAREST = 2


def _primary_work_area() -> tuple[int, int, int, int]:
    class RECT(ctypes.Structure):
        _fields_ = [
            ("left", ctypes.c_long),
            ("top", ctypes.c_long),
            ("right", ctypes.c_long),
            ("bottom", ctypes.c_long),
        ]

    rect = RECT()
    ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(rect), 0)
    return rect.left, rect.top, rect.right, rect.bottom


def work_area(point: tuple[int, int] | None = None) -> tuple[int, int, int, int]:
    """Work area of the monitor holding ``point``, in physical pixels.

    ``SPI_GETWORKAREA`` only describes the primary monitor, so a taskbar on a
    second display put the tray popup back on the primary screen.
    """
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
        user32.MonitorFromPoint.restype = ctypes.c_void_p
        user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MONITORINFO)]
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        if point is None:
            monitor = user32.MonitorFromPoint(wintypes.POINT(0, 0), MONITOR_DEFAULTTOPRIMARY)
        else:
            monitor = user32.MonitorFromPoint(
                wintypes.POINT(int(point[0]), int(point[1])), MONITOR_DEFAULTTONEAREST
            )
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if monitor and user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            work = info.rcWork
            return work.left, work.top, work.right, work.bottom
    except Exception:
        logging.debug("work area", exc_info=True)
    return _primary_work_area()


def _launch_target() -> tuple[Path, bool]:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve(), True
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    return (pythonw if pythonw.exists() else Path(sys.executable)), False


def autostart_command() -> str:
    executable, frozen = _launch_target()
    if frozen:
        return f'"{executable}" --minimized'
    return f'"{executable}" "{Path(sys.argv[0]).resolve()}" --minimized'


def set_autostart(enabled: bool) -> None:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(key, APP_NAME)
            except FileNotFoundError:
                pass


def autostart_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, APP_NAME)
            return True
    except OSError:
        return False


class _ShellGuid(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _shell_guid(text: str) -> _ShellGuid:
    value = _ShellGuid()
    ctypes.memmove(ctypes.byref(value), uuid.UUID(text).bytes_le, ctypes.sizeof(value))
    return value


def start_menu_shortcut_path() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / f"{APP_NAME}.lnk"


def common_start_menu_shortcut_path() -> Path:
    program_data = os.environ.get("ProgramData") or r"C:\ProgramData"
    return Path(program_data) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / f"{APP_NAME}.lnk"


def is_elevated() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        logging.debug("elevation check", exc_info=True)
        return False


def ensure_common_start_menu_shortcut(exe: str | None = None) -> bool:
    """Mirror the shortcut into the all-users Start Menu when we have access.

    uTools scans both ProgramData and APPDATA Start Menu roots; the common copy
    makes the entry survive a different user context. A non-elevated portable
    run simply fails here and keeps the per-user shortcut.
    """
    if os.environ.get("AIRRELAY_INSTANCE_SUFFIX", "").strip():
        return False
    # ProgramData needs admin rights. Trying it from a normal logon launch only
    # spawned a hidden PowerShell on every start so it could fail.
    if not is_elevated():
        return False
    target = exe or (sys.executable if getattr(sys, "frozen", False) else None)
    if not target:
        return False
    target = str(Path(target).resolve())
    if not Path(target).is_file():
        return False
    return _shortcut_via_powershell(target, common_start_menu_shortcut_path())


def _shortcut_via_powershell(target: str, link: Path) -> bool:
    """Fallback for when ShellLink COM cannot write the Start Menu (token/ACL)."""
    def quote(value: str) -> str:
        return value.replace("'", "''")

    powershell = (
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    )
    executable = str(powershell) if powershell.is_file() else "powershell"
    script = (
        f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{quote(str(link))}');"
        f"$s.TargetPath='{quote(target)}';$s.Arguments='--show';"
        f"$s.WorkingDirectory='{quote(str(Path(target).parent))}';$s.IconLocation='{quote(target)},0';"
        f"$s.Description='{quote(APP_NAME)}';$s.Save()"
    )
    try:
        subprocess.run(
            [executable, "-NoProfile", "-NonInteractive", "-Command", script],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=15,
            check=False,
        )
        return link.is_file()
    except Exception:
        logging.exception("create Start Menu shortcut via PowerShell")
        return False


def ensure_start_menu_shortcut(exe: str | None = None) -> bool:
    """Create/update a Start Menu shortcut so launchers (uTools etc.) can index it.

    The portable build has no installer, so without this it only exists as an
    exe on disk and application launchers cannot find it. ``--show`` forces the
    device panel even when the app is configured to start minimized.
    """
    if os.environ.get("AIRRELAY_INSTANCE_SUFFIX", "").strip():
        return False
    target = exe or (sys.executable if getattr(sys, "frozen", False) else None)
    if not target:
        return False
    target = str(Path(target).resolve())
    if not Path(target).is_file():
        return False
    link = start_menu_shortcut_path()
    try:
        link.parent.mkdir(parents=True, exist_ok=True)
        ole32 = ctypes.windll.ole32
        ole32.CoCreateInstance.argtypes = [
            ctypes.POINTER(_ShellGuid), ctypes.c_void_p, ctypes.c_ulong,
            ctypes.POINTER(_ShellGuid), ctypes.POINTER(ctypes.c_void_p),
        ]
        ole32.CoCreateInstance.restype = ctypes.c_long
        ole32.CoInitialize(None)
        shell_link = _shell_guid("00021401-0000-0000-C000-000000000046")
        iid_link = _shell_guid("000214F9-0000-0000-C000-000000000046")
        iid_persist = _shell_guid("0000010B-0000-0000-C000-000000000046")
        obj = ctypes.c_void_p()
        if ole32.CoCreateInstance(
            ctypes.byref(shell_link), None, 1, ctypes.byref(iid_link), ctypes.byref(obj)
        ):
            return _shortcut_via_powershell(target, link)
        vtable = ctypes.cast(
            obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))
        ).contents

        def method(index: int, *args):
            proto = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *args)
            return proto(vtable[index])

        set_path = method(20, ctypes.c_wchar_p)
        set_description = method(7, ctypes.c_wchar_p)
        set_working_dir = method(9, ctypes.c_wchar_p)
        set_arguments = method(11, ctypes.c_wchar_p)
        set_icon = method(17, ctypes.c_wchar_p, ctypes.c_int)
        set_show = method(15, ctypes.c_int)
        release = method(2)
        query = method(0, ctypes.POINTER(_ShellGuid), ctypes.POINTER(ctypes.c_void_p))

        ok = (
            set_path(obj, target) == 0
            and set_description(obj, APP_NAME) == 0
            and set_working_dir(obj, str(Path(target).parent)) == 0
            and set_arguments(obj, "--show") == 0
            and set_icon(obj, target, 0) == 0
            and set_show(obj, 1) == 0
        )
        if not ok:
            release(obj)
            return _shortcut_via_powershell(target, link)

        persist = ctypes.c_void_p()
        if query(obj, ctypes.byref(iid_persist), ctypes.byref(persist)) != 0:
            release(obj)
            return _shortcut_via_powershell(target, link)
        pvtable = ctypes.cast(
            persist, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))
        ).contents
        save = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.c_wchar_p, wintypes.BOOL
        )(pvtable[6])
        saved = save(persist, str(link), True) == 0
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(pvtable[2])(persist)
        release(obj)
        if saved:
            logging.info("Start Menu shortcut updated: %s", link)
            return True
        return _shortcut_via_powershell(target, link)
    except Exception:
        logging.exception("create Start Menu shortcut")
        return _shortcut_via_powershell(target, link)


def open_sound_settings() -> None:
    os.startfile("ms-settings:sound")


def open_taskbar_settings() -> None:
    """Open the page that owns "select which icons appear on the taskbar".

    That toggle belongs to the user: the app writes the preference record but
    Windows exposes no API to flip it.
    """
    os.startfile("ms-settings:taskbar")
