"""AirRelay - stream Windows system audio to AirPlay speakers.

Run:  .venv\\Scripts\\python main.py
The device list is a tray popup. Settings is the only standalone window.
"""

from __future__ import annotations

import asyncio
import ctypes
import logging
import os
import queue
import re
import socket
import sys
import tempfile
import threading
import time
import tkinter as tk
from logging.handlers import RotatingFileHandler
from pathlib import Path

import customtkinter as ctk
import pyatv
import pystray
from pyatv import const

from airrelay import APP_NAME, APP_VERSION
from airrelay.audio import (
    CaptureHub,
    LocalSpeakerMute,
)
from airrelay.config import (
    CAPTURE_INPUT_IDLE_S,
    DEFAULT_LATENCY_MS,
    DEVICE_STALE_S,
    LATENCY_PRESETS,
    RESCAN_EMPTY_STEPS_MS,
    RESCAN_INTERVAL_MS,
    RESUME_GAP_S,
    is_ipv4,
    load_settings,
    log_dir,
    save_settings,
)
from airrelay.devices import dedupe_discovered, device_identity
from airrelay.pairing import PairingFlow
from airrelay.platform_win import (
    SingleInstance,
    autostart_enabled,
    ensure_common_start_menu_shortcut,
    ensure_start_menu_shortcut,
    set_autostart,
)
from airrelay.pyatv_support import (
    apply_pyatv_patches,
    close_atv,
    is_mac_receiver,
    raop_receiver_packet_age,
    raop_recent_retransmits,
    raop_set_volume,
    set_airplay_latency_ms,
)
from airrelay.session import (
    Receiver,
    next_low_latency_action,
)
from airrelay.sessions import SessionRunner
from airrelay.theme import (
    APPEARANCE,
    INK,
    MUTED,
    WARN,
)
from airrelay.tray import (
    TrayIcon,
    make_app_icon,
    place_tray_icon_before_system,
    remember_tray_icon,
    write_icon_file,
)
from airrelay.ui.panel import PanelView
from airrelay.ui.panel_window import PanelController
from airrelay.ui.tray_policy import TrayManager
from airrelay.widgets import (
    RetroDialog,
    ellipsize,
)


# Retro-futurist palette as (light "paper", dark "phosphor") pairs.
def setup_logging() -> None:
    """Open the rotating log, falling back when the profile folder is unusable.

    A log file that cannot be opened used to kill the process before the tray
    existed; the only symptom was PyInstaller's "Unhandled exception in script"
    dialog. The file can be held by an indexer or another instance, and the
    profile can be read-only, so try the temp folder and then run without a
    file at all instead of failing to start.
    """
    handler = None
    failure = ""
    for folder in (log_dir(), Path(tempfile.gettempdir()) / APP_NAME / "logs"):
        try:
            folder.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                str(folder / "airrelay.log"),
                maxBytes=5 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            )
            break
        except OSError as exc:
            failure = f"{folder}: {exc}"
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    if handler is not None:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root_logger.addHandler(handler)
        if failure:
            logging.warning("log folder unavailable (%s); writing to %s", failure, handler.baseFilename)
    logging.getLogger("pyatv").setLevel(logging.INFO)


def install_exception_hooks() -> None:
    """Send every unhandled exception to the log file.

    The build is windowed (``console=False``), so ``sys.stdout``/``sys.stderr``
    are None and tkinter's default callback reporter cannot even print. Without
    these hooks a crash in a thread or a Tk callback left no trace anywhere.
    """

    def report(exc_type, exc, tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            return
        logging.critical("unhandled exception", exc_info=(exc_type, exc, tb))

    def report_thread(args) -> None:
        report(args.exc_type, args.exc_value, args.exc_traceback)

    sys.excepthook = report
    threading.excepthook = report_thread


def report_startup_failure(exc: BaseException) -> None:
    """Tell the user why the app did not start.

    A windowed build has no console, so a failure before the tray exists used to
    look like the program doing nothing at all.
    """
    logging.critical("startup failed", exc_info=exc)
    try:
        try:
            location = str(log_dir() / "airrelay.log")
        except Exception:
            location = "the log folder"
        message = (
            f"AirRelay could not start.\n\n{type(exc).__name__}: {exc}\n\n"
            f"Log: {location}\n\n"
            "Reinstalling keeps your settings and pairing data."
        )
        ctypes.windll.user32.MessageBoxW(None, message, APP_NAME, 0x00000010)
    except Exception:
        logging.debug("startup failure dialog", exc_info=True)


class AsyncLoop:
    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.set_exception_handler(self._log_loop_error)
        self.loop.run_forever()

    @staticmethod
    def _log_loop_error(_loop, context) -> None:
        exc = context.get("exception")
        message = context.get("message", "asyncio error")
        if exc is None:
            logging.error("asyncio: %s", message)
            return
        logging.error(
            "asyncio: %s", message, exc_info=(type(exc), exc, exc.__traceback__)
        )

    def submit(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)


class AirRelayApp:
    def __init__(self, root: ctk.CTk, instance: SingleInstance | None = None) -> None:
        self.root = root
        self.instance = instance
        self._modal = 0
        self.settings = load_settings()
        self.worker = AsyncLoop()
        self.hub = CaptureHub()
        self.sessions = SessionRunner(self)
        self.local_mute = LocalSpeakerMute()
        self.receivers: dict[str, Receiver] = {}
        self._ui_q: queue.Queue = queue.Queue()
        self._save_job: str | None = None
        self._latency_job: str | None = None
        self._scanning = False
        self._empty_scans = 0
        self._pending_auto_connect = set(self.settings["last_devices"]) if self.settings["auto_connect"] else set()
        self._closing = False
        self._audio_stats_at = 0.0
        self._mute_sync_at = 0.0
        self._capture_ui_at = 0.0
        self._capture_text = ""
        self._net_bad = False
        self._net_check_at = 0.0
        self._net_warn_at = 0.0
        self._firewall_hint_shown = False
        self._no_input = False
        self._silent_warned = False
        self._tray_check_at = 0.0
        self._last_tick = time.monotonic()
        self._source_warned = False
        self._mode = ctk.get_appearance_mode()

        ms = int(self.settings.get("latency_ms", DEFAULT_LATENCY_MS))
        self.latency_ms = tk.IntVar(value=set_airplay_latency_ms(ms))
        self.mute_local = tk.BooleanVar(value=self.settings.get("mute_local", True))
        self.auto_reconnect = tk.BooleanVar(value=self.settings.get("auto_reconnect", True))
        self.auto_connect = tk.BooleanVar(value=self.settings.get("auto_connect", True))
        self.start_minimized = tk.BooleanVar(value=self.settings.get("start_minimized", False))
        self.pairing = PairingFlow(self, self.worker)
        self.autostart = tk.BooleanVar(value=autostart_enabled())
        self._start_hidden = (
            "--minimized" in sys.argv
            or (self.start_minimized.get() and "--show" not in sys.argv)
        )

        self.view = PanelView(self)
        self.view.build()
        self.panel_ctl = PanelController(self.view.panel, self.root, self)
        self.tray = TrayIcon(
            APP_NAME,
            make_app_icon(False),
            APP_NAME,
            pystray.Menu(
                pystray.MenuItem("Devices", lambda *_: self.ui(self.panel_ctl.toggle), default=True),
                pystray.MenuItem("Settings", lambda *_: self.ui(self._show_settings)),
                pystray.MenuItem("Rescan", lambda *_: self.ui(self.scan)),
                pystray.MenuItem("Disconnect all", lambda *_: self.ui(self.disconnect_all)),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("About", lambda *_: self.ui(self._show_about)),
                pystray.MenuItem("Quit", lambda *_: self.ui(self._quit_app)),
            ),
        )
        self._tray_live = False
        self.tray_mgr = TrayManager(self.tray, self, settings=self.settings, save=self._save_soon)
        self.tray.ico_file = write_icon_file(False)
        remember_tray_icon()
        threading.Thread(target=self.tray.run, daemon=True).start()
        self.root.after(600, self.tray_mgr.keep_visible)
        self.root.after(30, self._drain_ui)
        self.root.after(40, self._tick)
        self.root.after(200, self.scan)
        if self.instance is not None:
            self.instance.start_listener(
                lambda: self.ui(self.panel_ctl.show),
                lambda: self.ui(self._quit_app),
            )

    # ---------- UI plumbing ----------

    def ui(self, fn) -> None:
        """Run fn on the Tk thread (safe to call from any thread)."""
        self._ui_q.put(fn)

    def _drain_ui(self) -> None:
        try:
            while True:
                self._ui_q.get_nowait()()
        except queue.Empty:
            pass
        except Exception:
            logging.exception("ui callback")
        if not self._closing:
            self.root.after(30, self._drain_ui)

    def _save_soon(self) -> None:
        if self._save_job:
            self.root.after_cancel(self._save_job)
        self._save_job = self.root.after(500, lambda: save_settings(self.settings))

    def set_status(self, text: str) -> None:
        self.view.status.configure(text=f"> {text}")

    # ---------- layout ----------

    @staticmethod
    def _panel_hwnd(win) -> int:
        """The real toplevel handle behind a Tk widget (CTk wraps it)."""
        try:
            user32 = ctypes.windll.user32
            user32.GetParent.restype = ctypes.c_void_p
            parent = int(user32.GetParent(win.winfo_id()) or 0)
            return parent or int(win.winfo_id())
        except Exception:
            logging.debug("window handle", exc_info=True)
            return 0

    # Dialogs and the tray are handed the application object, but the widgets
    # belong to PanelView. Forward the handful of lookups they share instead of
    # threading the view through every caller.
    @property
    def panel(self):
        return self.view.panel

    @property
    def settings_win(self):
        return self.view.settings_win

    @property
    def ico_path(self) -> str | None:
        return self.view.ico_path

    def label(self, *args, **kwargs):
        return self.view.label(*args, **kwargs)

    def text_button(self, *args, **kwargs):
        return self.view.text_button(*args, **kwargs)

    def _show_window(self) -> None:
        """Bring the panel up so a pairing prompt has a visible parent."""
        if self.view.panel.state() == "withdrawn":
            self.panel_ctl.show()

    # ---------- options ----------

    @staticmethod
    def _open_folder(path) -> None:
        try:
            path.mkdir(parents=True, exist_ok=True)
            os.startfile(path)
        except Exception:
            logging.exception("open folder %s", path)

    def _on_option(self, callback) -> None:
        if not self.auto_connect.get():
            self._pending_auto_connect.clear()
        self.settings.update(
            mute_local=self.mute_local.get(),
            auto_reconnect=self.auto_reconnect.get(),
            auto_connect=self.auto_connect.get(),
            start_minimized=self.start_minimized.get(),
        )
        self._save_soon()
        if callback:
            callback()

    def _on_autostart(self) -> None:
        try:
            set_autostart(self.autostart.get())
        except OSError as exc:
            self.autostart.set(autostart_enabled())
            RetroDialog(self, "ERROR", f"Could not enable launch at logon: {exc}", cancel=None).show()

    def _on_appearance(self, label: str) -> None:
        mode = APPEARANCE[label]
        if mode == self.settings.get("appearance"):
            return
        self.settings["appearance"] = mode
        self._save_soon()
        self._apply_appearance(mode)

    def _apply_appearance(self, mode: str) -> None:
        """Switch themes as a single visible step.

        customtkinter recolours every widget one at a time, and the Tk canvases
        (faders, scope) only pick up the new palette on the next 40 ms tick, so
        the change shows as a flash. Suspend painting on both windows, switch,
        repaint the canvases, then let Windows paint the result once.
        """
        windows = (self.view.panel, self.view.settings_win)
        for win in windows:
            self._suspend_paint(win, True)
        try:
            ctk.set_appearance_mode(mode)
            self._mode = ctk.get_appearance_mode()
            self._repaint_canvases()
        finally:
            for win in windows:
                self._suspend_paint(win, False)

    def _suspend_paint(self, win, suspend: bool) -> None:
        try:
            user32 = ctypes.windll.user32
            hwnd = self._panel_hwnd(win)
            if not hwnd:
                return
            user32.SendMessageW(hwnd, 0x000B, 0 if suspend else 1, 0)  # WM_SETREDRAW
            if not suspend:
                # RDW_INVALIDATE | RDW_ALLCHILDREN | RDW_UPDATENOW
                user32.RedrawWindow(hwnd, None, None, 0x0001 | 0x0080 | 0x0100)
        except Exception:
            logging.debug("suspend paint", exc_info=True)

    def _repaint_canvases(self) -> None:
        """Repaint the widgets that do not follow the theme on their own."""
        for fader in self.view.faders:
            try:
                fader.redraw()
            except Exception:
                logging.debug("fader redraw", exc_info=True)
        if self.view.panel.state() != "withdrawn":
            try:
                self.view.scope.tick(self.hub.scope, time.monotonic() - self.hub.last_audio < 0.2)
            except Exception:
                logging.debug("scope repaint", exc_info=True)

    def _on_preset(self, name: str) -> None:
        if name in LATENCY_PRESETS:
            value = LATENCY_PRESETS[name]
            if value < DEFAULT_LATENCY_MS:
                if not RetroDialog(
                    self,
                    "LOW LATENCY",
                    "Below 180 ms the buffer margin is thin and Wi-Fi jitter can drop the stream.\n400 ms is recommended. Use it anyway?",
                    ok="USE",
                    cancel="CANCEL",
                ).show():
                    self.view.preset.set(
                        next(
                            (n for n, v in LATENCY_PRESETS.items() if v == self.latency_ms.get()),
                            "Custom",
                        )
                    )
                    return
            self._set_latency(value, 300)

    def _set_latency(self, value: float, apply_after_ms: int | None) -> None:
        ms = set_airplay_latency_ms(int(value))
        for receiver in self.receivers.values():
            receiver.low_latency_failures = 0
        logging.info("latency set to %dms (apply_after=%s)", ms, apply_after_ms)
        self.latency_ms.set(ms)
        self.view.latency_label.configure(
            text=f"{ms:04d}", text_color=WARN if ms < DEFAULT_LATENCY_MS else INK
        )
        if abs(self.view.latency_slider.get() - ms) > 1:
            self.view.latency_slider.set(ms)
        self.view.preset.set(next((n for n, v in LATENCY_PRESETS.items() if v == ms), "Custom"))
        self.settings["latency_ms"] = ms
        self._save_soon()
        if apply_after_ms is None:
            return
        if self._latency_job:
            self.root.after_cancel(self._latency_job)
        self._latency_job = self.root.after(apply_after_ms, self._apply_latency)

    def _apply_latency(self) -> None:
        self._latency_job = None
        live = [r for r in self.receivers.values() if r.want and r.state == "streaming"
                and r.detail != f"{self.latency_ms.get()} ms"]
        if not live:
            return
        for r in live:
            r.restart = True
            r.fade_in = True
            self._stop_stream(r, fade_ms=160)
        if live:
            self.set_status(f"Reconnecting {len(live)} device(s) at {self.latency_ms.get()} ms…")

    # ---------- device list ----------



    def _on_switch(self, r: Receiver) -> None:
        self.connect(r) if r.widgets["switch"].get() else self.disconnect(r)

    def _set_state(self, r: Receiver, state: str, detail: str = "") -> None:
        r.state, r.detail = state, detail
        self.view.render(r)
        self._update_global_state()

    @staticmethod
    def _is_current(r: Receiver, epoch: int) -> bool:
        return r.want and r.epoch == epoch

    def _note_low_latency_failure(self, r: Receiver, epoch: int, latency: int, elapsed: float) -> str | None:
        if not self._is_current(r, epoch):
            return None
        action, failures = next_low_latency_action(
            r.low_latency_failures, latency, elapsed
        )
        r.low_latency_failures = failures
        return action

    def _set_state_for(self, r: Receiver, epoch: int, state: str, detail: str = "") -> None:
        if r.epoch == epoch:
            self._set_state(r, state, detail)

    def _update_global_state(self) -> None:
        live = [r for r in self.receivers.values() if r.want and r.state == "streaming"]
        active = [r for r in self.receivers.values() if r.want]
        if live and self.mute_local.get():
            try:
                self.local_mute.sync()
            except Exception:
                logging.exception("mute failed")
                self.set_status("Could not mute this PC; streaming is unaffected")
        else:
            self.local_mute.restore()
        if live and self.hub.virtual_device:
            if not self._source_warned:
                self._source_warned = True
                try:
                    self.tray.notify(
                        "The capture source is a virtual audio device, which can add latency and noise; switch Windows sound settings to a physical speaker.",
                        APP_NAME,
                    )
                except Exception:
                    logging.exception("virtual source notification")
        else:
            self._source_warned = False
        self.view.scope.set_content([r.name for r in live], self.latency_ms.get(), linking=bool(active))
        try:
            if self._tray_live != bool(live):
                self._tray_live = bool(live)
                self.tray.set_state(self._tray_live)
            self.tray.title = f"{APP_NAME} - streaming to {len(live)} device(s)" if live else APP_NAME
            place_tray_icon_before_system()
        except Exception:
            logging.debug("tray state update", exc_info=True)
        if live:
            warning = " · VIRTUAL OUT" if self.hub.virtual_device else ""
            if self._no_input:
                warning += " · no audio input"
            self.set_status("ON AIR → " + " / ".join(r.name for r in live) + warning)
        elif active:
            states = {r.state for r in active}
            if "pairing" in states:
                text = "PAIR / waiting for the device"
            elif "reconnecting" in states:
                text = "RETRY / restoring the connection"
            elif "error" in states:
                text = "FAULT / connection failed"
            else:
                text = "LINK / connecting to the AirPlay device"
            # The row only shows the state code, so a retry loop used to give no
            # hint about what went wrong or when the next attempt is.
            if len(active) == 1 and active[0].detail:
                text = f"{text} · {ellipsize(active[0].detail, 44)}"
            self.set_status(text)
        elif not self._scanning:
            self.set_status(f"Found {len(self.receivers)} device(s)")

    def _on_volume(self, r: Receiver, value: float) -> None:
        r.volume = int(value)
        r.widgets["vol_label"].configure(text=f"{r.volume:03d}")
        self.settings.setdefault("volumes", {})[r.identifier] = r.volume
        self._save_soon()
        if r.want and r.atv is not None and r.state == "streaming":
            r.volume_pending = False
            self.worker.loop.call_soon_threadsafe(self._kick_volume, r)
        else:
            # Nothing to send to yet. Remember that the fader is newer than the
            # speaker's own value, so the next session pushes it instead of
            # adopting whatever the device reports.
            r.volume_pending = True

    def _kick_volume(self, r: Receiver) -> None:
        # Runs on the asyncio thread, so checking/starting the sender can't race.
        if r.atv is None or not r.want or r.state != "streaming":
            return
        if r.volume_task is None or r.volume_task.done():
            r.volume_task = asyncio.ensure_future(self._volume_sender(r, r.atv))

    async def _volume_sender(self, r: Receiver, atv) -> None:
        """Send volume while the slider moves: one request in flight, always the latest value."""
        sent = None
        while r.atv is atv and r.want and r.state == "streaming" and sent != r.volume:
            sent = r.volume
            await raop_set_volume(atv, sent)

    # ---------- discovery ----------

    def scan(self) -> None:
        if self._scanning or self._closing:
            return
        self._scanning = True
        self.view.refresh_btn.configure(state="disabled", text="····")
        if not any(r.want for r in self.receivers.values()):
            self.set_status("SCANNING… looking for AirPlay devices")
        future = self.worker.submit(self._scan(list(self.settings.get("manual_hosts", []))))
        future.add_done_callback(lambda f: self.ui(lambda: self._scan_done(f)))

    async def _scan(self, hosts: list[str]):
        loop = self.worker.loop
        jobs = [pyatv.scan(loop, timeout=5)]
        if hosts:
            jobs.append(pyatv.scan(loop, timeout=5, hosts=hosts))
        results = await asyncio.gather(*jobs, return_exceptions=True)
        found = []
        for res in results:
            if isinstance(res, BaseException):
                logging.warning("scan failed: %s", res)
                continue
            for conf in res:
                if conf.get_service(const.Protocol.RAOP):
                    found.append(conf)
        return dedupe_discovered(found)

    def _scan_done(self, future) -> None:
        self._scanning = False
        if self._closing:
            return
        self.view.refresh_btn.configure(state="normal", text="SCAN")
        try:
            found = future.result()
        except Exception as exc:
            logging.exception("scan")
            found = []
            self.set_status(f"Scan failed: {exc}")
        now = time.monotonic()
        volumes = self.settings.setdefault("volumes", {})
        seen: set[str] = set()
        for conf in found:
            identity = device_identity(conf)
            identifier = conf.identifier or identity
            seen.add(identity)
            r = self.receivers.get(identity)
            if r is None:
                volume = int(volumes.get(identifier, volumes.get(identity, 50)))
                r = Receiver(
                    identifier=identifier,
                    conf=conf,
                    name=conf.name,
                    address=str(conf.address),
                    volume=volume,
                    last_seen=now,
                )
                self.receivers[identity] = r
                self.view.add_row(r)
            else:
                old_identifier = r.identifier
                r.identifier = identifier
                r.conf = conf
                r.name = conf.name
                r.address = str(conf.address)
                r.last_seen = now
                if old_identifier != identifier:
                    if old_identifier in self._pending_auto_connect:
                        self._pending_auto_connect.remove(old_identifier)
                        self._pending_auto_connect.add(identifier)
                    if old_identifier in volumes:
                        volumes.setdefault(identifier, volumes[old_identifier])
                    self.settings["last_devices"] = [
                        identifier if item == old_identifier else item
                        for item in self.settings.get("last_devices", [])
                    ]
                self.view.render(r)
        # The list used to only ever grow. Keep a device that was switched on
        # (the session runner is reconnecting to it) and drop the rest once they
        # have been missing for a while.
        for identity, r in list(self.receivers.items()):
            if identity in seen or r.want:
                continue
            if now - r.last_seen > DEVICE_STALE_S:
                logging.info("device %s left the network; removing its row", r.name)
                self.view.remove_row(r)
                del self.receivers[identity]
        if not self.receivers:
            self.view.show_empty()
        if self._pending_auto_connect and self.auto_connect.get():
            for identity in seen:
                r = self.receivers[identity]
                if r.identifier in self._pending_auto_connect:
                    self.connect(r)
        self._update_global_state()
        if self.receivers:
            self._empty_scans = 0
            delay = RESCAN_INTERVAL_MS
        else:
            delay = RESCAN_EMPTY_STEPS_MS[min(self._empty_scans, len(RESCAN_EMPTY_STEPS_MS) - 1)]
            self._empty_scans += 1
        self.root.after(delay, self.scan)

    def add_manual(self) -> None:
        def validate(value: str) -> str | None:
            text = value.strip()
            if not text:
                return "ERR · enter an IPv4 address or host name"
            if is_ipv4(text):
                return None
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.\-]{0,252}", text):
                return None
            return f'ERR · "{text}" is not an IPv4 address or host name'

        entered = RetroDialog(
            self,
            "ADD DEVICE",
            "Enter the AirPlay device's IPv4 address or host name",
            entry="192.168.1.20",
            ok="ADD",
            validate=validate,
        ).show()
        if not entered or not isinstance(entered, str):
            return
        text = entered.strip()
        if not is_ipv4(text):
            # A host name has to be resolved first; a slow lookup must not
            # freeze the panel, so do it off the UI thread.
            threading.Thread(
                target=self._resolve_host,
                args=(text,),
                name="AirRelayResolveHost",
                daemon=True,
            ).start()
            return
        self._remember_host(text)

    def _resolve_host(self, name: str) -> None:
        try:
            infos = socket.getaddrinfo(name, None, family=socket.AF_INET, proto=socket.IPPROTO_TCP)
        except OSError as exc:
            logging.warning("could not resolve %s: %s", name, exc)
            infos = []
        address = str(infos[0][4][0]) if infos else None
        self.ui(lambda: self._host_resolved(name, address))

    def _host_resolved(self, name: str, address: str | None) -> None:
        if not address:
            RetroDialog(
                self,
                "ADD DEVICE",
                f'Could not resolve "{name}".\nEnter the device IP address instead.',
                ok="OK",
                cancel=None,
            ).show()
            return
        self._remember_host(address)

    def _remember_host(self, address: str) -> None:
        hosts = self.settings.setdefault("manual_hosts", [])
        if address not in hosts:
            hosts.append(address)
            self._save_soon()
        self.scan()

    # ---------- streaming ----------

    def _remember(self) -> None:
        # A remembered speaker may answer a later scan than the others.
        pending = [ident for ident in self.settings["last_devices"] if ident in self._pending_auto_connect]
        self.settings["last_devices"] = pending + [r.identifier for r in self.receivers.values() if r.want]
        self._save_soon()

    def connect(self, r: Receiver) -> None:
        if r.want:
            return
        self._start_session(r)

    def _start_session(self, r: Receiver) -> int:
        """Start a new connection generation while keeping the switch on."""
        self._pending_auto_connect.discard(r.identifier)
        r.epoch += 1
        epoch = r.epoch
        r.want = True
        r.auth_pending = False
        r.restart = False
        service = r.conf.get_service(const.Protocol.RAOP)
        r.screen_pin = bool(
            is_mac_receiver(r.conf)
            and not (service and service.requires_password)
        )
        self._remember()
        self._set_state(r, "connecting")
        r.future = self.worker.submit(self.sessions.run(r, epoch))
        return epoch

    def disconnect(self, r: Receiver) -> None:
        r.epoch += 1
        r.want = False
        r.auth_pending = False
        self._remember()
        self._stop_stream(r)
        self._set_state(r, "idle")

    def disconnect_all(self) -> None:
        self._pending_auto_connect.clear()
        for r in self.receivers.values():
            if r.want:
                self.disconnect(r)
        self._remember()

    def _stop_stream(self, r: Receiver, fade_ms: int = 0) -> None:
        source, atv = r.source, r.atv
        if source is not None:
            if fade_ms > 0:
                source.ramp_gain(0.0, fade_ms)
                self.root.after(fade_ms, source.stop)
            else:
                source.stop()
        if atv is not None:
            async def _stop():
                if fade_ms > 0:
                    await asyncio.sleep(fade_ms / 1000)
                try:
                    await atv.remote_control.stop()
                except Exception:
                    logging.debug("remote_control.stop", exc_info=True)
                # Let the stream task send TEARDOWN and close the RTSP session;
                # closing it here races the receiver's teardown and can make the
                # next (especially low-latency) session die a few seconds in.
                await asyncio.sleep(1.5)
                if r.atv is atv:
                    await close_atv(atv)
            self.worker.submit(_stop())

    # ---------- pairing / credentials ----------

    def _end_session(self, r: Receiver, epoch: int, state: str, detail: str = "") -> None:
        """Invalidate a generation and leave the switch off with a stable final state."""
        if r.epoch != epoch:
            return
        r.epoch += 1
        r.want = False
        r.auth_pending = False
        r.pin_prompted = False
        self._remember()
        self._set_state(r, state, detail)




    def _adopt_volume(self, r: Receiver, epoch: int, pct: int) -> None:
        if r.epoch != epoch:
            return
        pct = max(0, min(100, int(pct)))
        if pct == r.volume:
            return
        r.volume = pct
        if r.widgets:
            r.widgets["vol_label"].configure(text=f"{pct:03d}")
            fader = r.widgets.get("fader")
            if fader is not None:
                fader.set(pct)
        self.settings.setdefault("volumes", {})[r.identifier] = pct
        self._save_soon()


    # ---------- misc ----------

    def _after_resume(self, gap: float) -> None:
        """Rebuild every live session and the capture after system sleep.

        Sockets and the WASAPI endpoint do not survive suspend: the RTSP session
        stays half-open (the UI keeps saying ON AIR) and the loopback device
        stops delivering callbacks even though the stream keeps playing silence.
        """
        live = [r for r in self.receivers.values() if r.want and r.state == "streaming"]
        if not live and not self.hub.running:
            return
        logging.warning(
            "resumed after %.0fs; rebuilding %d session(s) and the audio capture",
            gap,
            len(live),
        )
        self._no_input = False
        self._silent_warned = False
        # Reopening the device waits for the old capture thread to exit; keep
        # that off the UI thread so the panel does not freeze after a resume.
        threading.Thread(
            target=self.hub.restart_capture,
            name="AirRelayCaptureRestart",
            daemon=True,
        ).start()
        for r in live:
            r.restart = True
            r.fade_in = False
            self._stop_stream(r, fade_ms=0)

    def _tick(self) -> None:
        """Run one UI tick, then always queue the next one.

        An unexpected exception used to skip the re-arm at the end of the body,
        which stopped the whole 40 ms loop (status, mute sync, jitter detection,
        resume recovery, tray checks) with nothing logged: a windowed build has
        no console to print to.
        """
        if self._closing:
            return
        try:
            self._tick_once()
        except Exception:
            logging.exception("ui tick")
        if not self._closing:
            self.root.after(40, self._tick)

    def _tick_once(self) -> None:
        now = time.monotonic()
        gap = now - self._last_tick
        self._last_tick = now
        if gap > RESUME_GAP_S:
            # The UI loop only stalls like this across system sleep. Every
            # session's sockets and the WASAPI capture are stale by then. A
            # 60 s threshold missed the common short sleep entirely.
            self._after_resume(gap)
        if (self.mute_local.get()
                and any(r.state == "streaming" for r in self.receivers.values())
                and self.local_mute.device_id != self.hub.render_id
                and now - self._mute_sync_at >= 1.0):
            self._mute_sync_at = now
            try:
                self.local_mute.sync(self.hub.render_id)
            except Exception:
                logging.exception("sync mute")
        self._log_audio_stats()
        if now - self._net_check_at >= 2.0:
            self._net_check_at = now
            live = any(r.want and r.state == "streaming" for r in self.receivers.values())
            packets = raop_recent_retransmits() if live else 0
            if live and packets >= 30:
                self._net_bad = True
                current = self.latency_ms.get()
                if current < 400:
                    logging.warning(
                        "network jitter (%d retransmits/10s); raising latency %d -> 400ms",
                        packets,
                        current,
                    )
                    self.set_status("NET / jitter · buffer raised to 400 ms")
                    self._set_latency(400, 0)
                    if now - self._net_warn_at >= 600:
                        self._net_warn_at = now
                        try:
                            self.tray.notify(
                                "Network jitter: the buffer was raised to 400 ms automatically.",
                                APP_NAME,
                            )
                        except Exception:
                            logging.exception("network warning notification")
                else:
                    self.set_status("NET / jitter · 1000 ms recommended")
                    if now - self._net_warn_at >= 600:
                        self._net_warn_at = now
                        try:
                            self.tray.notify(
                                "Heavy network jitter: set the buffer to 1000 ms or use a wired connection.",
                                APP_NAME,
                            )
                        except Exception:
                            logging.exception("network warning notification")
            elif self._net_bad:
                self._net_bad = False
                self._update_global_state()
        if now - self._capture_ui_at >= 1.0:
            self._capture_ui_at = now
            source_name = self.hub.device_name or "not open"
            age = self.hub.audio_age()
            no_input = age is not None and age > CAPTURE_INPUT_IDLE_S
            text = ("VIRTUAL / " if self.hub.virtual_device else "") + ellipsize(source_name, 30)
            if no_input:
                text += " · no signal"
            if text != self._capture_text:
                self._capture_text = text
                self.view.capture_label.configure(
                    text=text,
                    text_color=WARN if (self.hub.virtual_device or no_input) else MUTED,
                )
                hint = ""
                if self.hub.virtual_device:
                    hint = "A virtual output adds latency and noise. Switch Windows sound settings to a physical speaker."
                elif no_input:
                    hint = (
                        "The speaker is connected, but the default playback device is producing no audio (it may be a monitor or speaker in standby). "
                        "Switch the Windows default playback device to the one you are using; click here for sound settings."
                    )
                if hint:
                    if self.view.capture_hint.cget("text") != hint:
                        self.view.capture_hint.configure(text=hint)
                    if not self.view.capture_hint.winfo_manager():
                        self.view.capture_hint.pack(
                            fill="x",
                            pady=(0, 8),
                            after=self.view.capture_label.master,
                        )
                elif self.view.capture_hint.winfo_manager():
                    self.view.capture_hint.pack_forget()
            live = [r for r in self.receivers.values() if r.want and r.state == "streaming"]
            if bool(live) and no_input != self._no_input:
                self._no_input = bool(live) and no_input
                self._update_global_state()
                if self._no_input and not self._silent_warned:
                    self._silent_warned = True
                    logging.warning(
                        "capture delivered no audio for %.0fs while streaming",
                        age or 0.0,
                    )
                    try:
                        self.tray.notify(
                            "The speaker is connected, but the PC has no audio input: the default playback device may be asleep, "
                            "disconnected, or switched to a device with no audio. It recovers as soon as sound plays.",
                            APP_NAME,
                        )
                    except Exception:
                        logging.exception("silent capture notification")
        current_mode = ctk.get_appearance_mode()
        if self._mode != current_mode:  # Windows switched while following the system
            # The assignment used to sit inside this comment, so _mode never
            # caught up and every 40 ms tick redrew every fader.
            self._mode = current_mode
            self._repaint_canvases()
        if self.view.panel.state() != "withdrawn":
            self.view.scope.tick(self.hub.scope, time.monotonic() - self.hub.last_audio < 0.2)
        if self.hub.error and any(r.want for r in self.receivers.values()):
            self.set_status(f"Capturing system audio failed: {self.hub.error}")
        if now - self._tray_check_at >= 30.0:
            self._tray_check_at = now
            self.tray_mgr.ensure_visible()

    def _log_audio_stats(self) -> None:
        now = time.monotonic()
        if now - self._audio_stats_at < 10:
            return
        self._audio_stats_at = now
        for r in self.receivers.values():
            source = r.source
            if source is None or not r.want:
                continue
            buffered, underruns, partial, trims, peak = source.snapshot()
            age = raop_receiver_packet_age(r.atv) if r.atv is not None else None
            logging.info(
                "audio %s: buffer=%.0fms peak=%.0fms underruns=%d partial=%d "
                "trims=%d capture_overflows=%d link_rx=%s",
                r.name,
                buffered,
                peak,
                underruns,
                partial,
                trims,
                self.hub.input_overflows,
                f"{age:.1f}s" if age is not None else "n/a",
            )

























    # ---------- tray host hooks ----------

    def closing(self) -> bool:
        return self._closing

    def after(self, delay_ms: int, fn) -> None:
        self.root.after(delay_ms, fn)

    def panel_hidden(self) -> bool:
        return self.view.panel.state() == "withdrawn"

    def no_tray(self) -> bool:
        return self._no_tray

    def modal(self) -> int:
        return self._modal

    def show_panel(self) -> None:
        self.panel_ctl.show()

    def enter_no_tray(self) -> None:
        """No icon means no way back to a hidden popup: keep it on screen."""
        self._no_tray = True
        self._no_tray_exit = self.view.text_button(self.view.header, "Quit", self._quit_app)
        self._no_tray_exit.pack(side="right", padx=(8, 0))
        self.view.panel.protocol("WM_DELETE_WINDOW", self.view.panel.iconify)

    def leave_no_tray(self) -> None:
        self._no_tray = False
        if self._no_tray_exit is not None:
            try:
                self._no_tray_exit.destroy()
            except Exception:
                logging.debug("remove exit button", exc_info=True)
        self._no_tray_exit = None
        try:
            self.view.panel.protocol("WM_DELETE_WINDOW", self.view.panel.withdraw)
        except Exception:
            logging.debug("restore panel close handler", exc_info=True)

    def set_tray_status(self, text: str) -> None:
        label = getattr(self, "tray_status", None)
        if label is None:
            return
        try:
            label.configure(text=text)
        except Exception:
            logging.debug("tray status label", exc_info=True)

    def ask_taskbar_permission(self) -> bool:
        return bool(
            RetroDialog(
                self,
                "TASKBAR PERMISSION",
                "Windows put the AirRelay icon in the taskbar overflow area.\n\n"
                "In the Taskbar settings that opens, choose \"Select which icons appear on the taskbar\""
                "and turn AirRelay on. This is a one-time setting: the program path is fixed,"
                "so upgrades will not lose it again.",
                ok="Open settings",
                cancel="Later",
            ).show()
        )

    # ---------- dialogs used by the pairing flow ----------

    def _dialog_password(self, r: Receiver):
        entered = RetroDialog(
            self, "PASSWORD", f"{r.name} is protected by an AirPlay password:", entry="", ok="CONNECT",
        ).show()
        return entered if isinstance(entered, str) else None

    def _dialog_pair_code(self, r: Receiver):
        entered = RetroDialog(
            self, "PAIR", f"Enter the 4-digit pairing code shown on {r.name}:", entry="0000", ok="PAIR",
            validate=lambda v: None if v.isdigit() and len(v) == 4 else "ERR · enter 4 digits",
        ).show()
        return entered if isinstance(entered, str) else None

    def _dialog_device_code(self, r: Receiver, code: str) -> bool:
        return bool(
            RetroDialog(
                self, "PAIR", f"Enter this code on {r.name}:  {code}", ok="DONE",
            ).show()
        )

    def _dialog_screen_pin(self, r: Receiver):
        entered = RetroDialog(
            self, "PAIR", f"Enter the 4-digit code shown on {r.name}:", entry="0000", ok="PAIR",
            validate=lambda v: None if v.isdigit() and len(v) == 4 else "ERR · enter 4 digits",
        ).show()
        return entered if isinstance(entered, str) else None

    def _dialog_access_denied(self, r: Receiver, where: str) -> None:
        RetroDialog(
            self, "ACCESS DENIED",
            f"{r.name} only allows specific devices and did not offer a pairing code.\n\nIn {where}, "
            "set \"Allow AirPlay\" to \"Anyone on the same network\", then switch ON again.",
            ok="OK", cancel=None,
        ).show()

    def _show_settings(self) -> None:
        if self.view.panel.state() != "withdrawn" and not self._no_tray:
            self.view.panel.withdraw()
        self.tray_mgr.refresh_status()
        win = self.view.settings_win
        win.deiconify()
        win.lift()
        win.focus_force()

    def _show_about(self) -> None:
        RetroDialog(
            self,
            "ABOUT",
            (
                f"AirRelay {APP_VERSION}\n\n"
                "Windows system audio → AirPlay / RAOP\n"
                "Realtime PCM · multi-room · tray resident · auto reconnect\n\n"
                "For personal learning and research use only."
            ),
            ok="OK",
            cancel=None,
        ).show()

    def _quit_app(self) -> None:
        if self._closing:
            return
        self._closing = True
        # Whatever fails below, the process must actually exit: an exception
        # here used to leave a windowless zombie that an upgrade then had to
        # kill, which in turn left the PC muted and a ghost tray icon behind.
        try:
            futures = []
            for r in self.receivers.values():
                r.want = False
                self._stop_stream(r)
                if r.future is not None:
                    futures.append(r.future)
            deadline = time.monotonic() + 4
            for f in futures:
                try:
                    f.result(timeout=max(0.1, deadline - time.monotonic()))
                except Exception:
                    logging.debug("shutdown task", exc_info=True)
            self.hub.shutdown()
            self.local_mute.restore()
            save_settings(self.settings)
            try:
                self.tray.stop()
            except Exception:
                logging.debug("tray stop", exc_info=True)
        finally:
            self.root.destroy()


def main() -> None:
    instance = SingleInstance()
    if instance.already_running:
        if "--quit" in sys.argv:
            # Installs and upgrades use this so the old process exits cleanly:
            # settings saved, speakers unmuted, tray icon removed.
            instance.request_quit()
        else:
            instance.activate_existing()
        instance.close()
        return

    winmm = ctypes.windll.winmm
    winmm.timeBeginPeriod(1)
    app = None
    try:
        setup_logging()
        install_exception_hooks()
        # A killed process could not unmute the PC; do it before anything else.
        LocalSpeakerMute().recover_leftover_mute()
        ensure_start_menu_shortcut()
        ensure_common_start_menu_shortcut()
        apply_pyatv_patches()
        settings = load_settings()
        ctk.set_appearance_mode(settings.get("appearance", "dark"))
        root = ctk.CTk()
        root.withdraw()  # owner window stays hidden; the tray popup and settings are toplevels
        root.report_callback_exception = lambda exc, val, tb: logging.critical(
            "Tk callback failed", exc_info=(exc, val, tb)
        )
        app = AirRelayApp(root, instance)
        root.mainloop()
    except Exception as exc:
        # Nothing has been shown yet: without this the process just disappears.
        report_startup_failure(exc)
    finally:
        if app is not None:
            try:
                app.local_mute.restore()
            except Exception:
                logging.exception("restore mute on exit")
        instance.close()
        winmm.timeEndPeriod(1)


if __name__ == "__main__":
    main()
