"""The device popup and the settings window.

A component: it owns every widget the application talks to and reaches back
into the application only through its public methods (callbacks, options,
dialogs). Nobody else touches these widget attributes directly.
"""

from __future__ import annotations

import logging
import tkinter as tk
from typing import Literal

import customtkinter as ctk

from airrelay.config import (
    APP_NAME,
    APP_VERSION,
    LATENCY_PRESETS,
    MAX_LATENCY_MS,
    MIN_LATENCY_MS,
    app_dir,
    log_dir,
)
from airrelay.platform_win import open_sound_settings, open_taskbar_settings
from airrelay.session import Receiver
from airrelay.theme import (
    APPEARANCE,
    BG,
    BTN_FONT,
    BTN_H,
    BTN_W,
    FONT,
    HOVER,
    INK,
    LINE,
    LINE_STRONG,
    MONO,
    MUTED,
    PANEL_H,
    PANEL_W,
    WARN,
)
from airrelay.tray import make_app_icon, write_icon_file
from airrelay.ui.panel_window import PanelController
from airrelay.ui.settings_window import SettingsWindow
from airrelay.widgets import Choice, Fader, PanelWindow, Scope, Toggle, ellipsize


class SettingsScrollFrame(ctk.CTkScrollableFrame):
    """Keep the settings scrollbar in the right inset of the full-width viewport."""

    def __init__(self, master) -> None:
        super().__init__(master, fg_color="transparent", corner_radius=0,
                         scrollbar_button_color=BG, scrollbar_button_hover_color=LINE)
        # The window is constructed while withdrawn, so its canvas can
        # receive its final width before the embedded frame is mapped.
        self._parent_canvas.bind("<Map>", self._fit_frame_dimensions_to_canvas, add="+")

    def _create_grid(self) -> None:
        super()._create_grid()
        self._scrollbar.grid_forget()
        self._scrollbar.configure(width=12)
        self._scrollbar.place(relx=1, rely=0, relheight=1, anchor="ne")

    def scroll_to_top(self) -> None:
        self._parent_canvas.yview_moveto(0)


class PanelView:
    """Owns the panel, the settings window and the device rows."""

    def __init__(self, app) -> None:
        self.app = app
        self.ico_path: str | None = None
        self.faders: list[Fader] = []

    @staticmethod
    def font(size: int, weight: Literal["normal", "bold"] = "normal", mono: bool = False) -> ctk.CTkFont:
        return ctk.CTkFont(family=MONO if mono else FONT, size=size, weight=weight)

    def label(self, parent, text: str, size: int = 12, color=INK, mono: bool = False,
              weight: Literal["normal", "bold"] = "normal", **kw) -> ctk.CTkLabel:
        return ctk.CTkLabel(parent, text=text, font=self.font(size, weight, mono), text_color=color, **kw)

    def rule(self, parent, pady=0, padx=0) -> None:
        ctk.CTkFrame(parent, height=1, fg_color=LINE, corner_radius=0).pack(fill="x", pady=pady, padx=padx)

    def text_button(self, parent, text: str, command) -> ctk.CTkButton:
        return ctk.CTkButton(parent, text=text, command=command, width=BTN_W, height=BTN_H, corner_radius=0,
                             border_width=1, border_color=LINE_STRONG, fg_color="transparent",
                             hover_color=HOVER, text_color=INK, font=BTN_FONT)

    def slider(self, parent, from_: float, to: float, command, snap: bool = False) -> Fader:
        fader = Fader(parent, parent.winfo_toplevel(), from_, to, command=command, snap=snap)
        self.faders.append(fader)
        return fader

    def build(self) -> None:
        self.ico_path: str | None = None
        try:
            self.ico_path = write_icon_file(True)
        except Exception:
            logging.exception("window icon")

        # Device list is a borderless tray popup, not a taskbar window.
        panel = PanelWindow(self.app.root)
        self.panel = panel
        panel.withdraw()
        panel.title(APP_NAME)
        panel.geometry(f"{PANEL_W}x{PANEL_H}")
        panel.configure(fg_color=LINE_STRONG)
        panel.protocol("WM_DELETE_WINDOW", panel.withdraw)
        panel.bind("<Escape>", lambda _e: self.app.panel_ctl.on_escape())
        panel.bind("<Deactivate>", lambda _e: self.app.panel_ctl.on_deactivate())
        # Reserve the outline outside the content so the device scrollbar cannot cover it.
        shell = ctk.CTkFrame(panel, fg_color=BG, corner_radius=0, border_width=0)
        shell.pack(fill="both", expand=True, padx=1, pady=1)

        header = ctk.CTkFrame(shell, fg_color="transparent")
        header.pack(fill="x", padx=16, pady=(14, 10))
        self.header = header
        self.app._no_tray = False
        self.app._no_tray_exit = None
        brand = ctk.CTkFrame(header, fg_color="transparent")
        brand.pack(side="left")
        self.label(brand, "AIRRELAY", 20, mono=True, weight="bold").pack(anchor="w")
        self.label(brand, f"CONTROL UNIT / {APP_VERSION}", 8, MUTED, mono=True).pack(anchor="w")
        ctk.CTkButton(header, text="Settings", width=BTN_W, height=BTN_H, corner_radius=0, border_width=1,
                      border_color=LINE_STRONG, fg_color="transparent", hover_color=HOVER, text_color=INK,
                      font=self.font(12, "bold"), command=self.app._show_settings).pack(side="right")

        self.scope = Scope(shell, self)
        self.scope.latency = self.app.latency_ms.get()
        self.scope.canvas.pack(fill="x", padx=16)

        actions = ctk.CTkFrame(shell, fg_color="transparent")
        actions.pack(fill="x", padx=16, pady=(14, 8))
        self.text_button(actions, "+ IP", self.app.add_manual).pack(side="right")
        self.refresh_btn = self.text_button(actions, "SCAN", self.app.scan)
        self.refresh_btn.pack(side="right", padx=(0, 8))
        self.rule(shell, padx=16)

        self.status = self.label(shell, "", 10, MUTED, mono=True, anchor="w")
        self.status.pack(side="bottom", fill="x", padx=16, pady=(4, 10))
        ctk.CTkFrame(shell, height=1, fg_color=LINE, corner_radius=0).pack(side="bottom", fill="x", padx=16)
        self._devices_page(shell).pack(fill="both", expand=True, padx=(16, 0))
        panel.withdraw()
        if not self.app._start_hidden:
            self.app.root.after(300, lambda: self.app.panel_ctl.show())

        settings = SettingsWindow(self.app.root)
        self.settings_win = settings
        settings.withdraw()
        settings.title("Settings")
        settings.geometry("460x520")
        settings.minsize(460, 460)
        settings.resizable(False, True)
        settings.configure(fg_color=BG)
        settings.protocol("WM_DELETE_WINDOW", settings.withdraw)
        if self.ico_path:
            settings.after(250, lambda: settings.iconbitmap(self.ico_path))
        self._settings_header(settings)
        self._settings_page(settings).pack(fill="both", expand=True, pady=(12, 12))
        settings.update_idletasks()
        PanelController.center_on_work_area(settings)
        settings.withdraw()

    def _settings_header(self, window: SettingsWindow) -> None:
        header = ctk.CTkFrame(window, fg_color=BG, corner_radius=0)
        header.pack(fill="x")
        icon = ctk.CTkImage(make_app_icon(True), size=(14, 14))
        mark = ctk.CTkLabel(header, text="", image=icon, width=14, height=36)
        mark.pack(side="left", padx=(16, 8))
        title = self.label(header, "Settings", 13, weight="bold", anchor="w", height=36)
        title.pack(side="left", fill="x", expand=True)
        for widget in (header, mark, title):
            widget.bind("<ButtonPress-1>", window.start_move)
            widget.bind("<Double-Button-1>", window.toggle_maximize)

        def caption_button(glyph: str, command) -> ctk.CTkButton:
            button = ctk.CTkButton(header, text=glyph, command=command, font=("Segoe MDL2 Assets", 10),
                                   width=44, height=36, corner_radius=0, border_width=0, fg_color=BG,
                                   text_color=INK, hover_color=HOVER)
            button.pack(side="left")
            return button

        caption_button("\ue921", window.iconify)
        maximize = caption_button("\ue922", window.toggle_maximize)
        caption_button("\ue8bb", window.withdraw)

        def sync_maximize_icon(event) -> None:
            if event.widget is window:
                glyph = "\ue923" if window.state() == "zoomed" else "\ue922"
                if maximize.cget("text") != glyph:
                    maximize.configure(text=glyph)

        window.bind("<Configure>", sync_maximize_icon, add="+")

    def _devices_page(self, root) -> ctk.CTkFrame:
        page = ctk.CTkFrame(root, fg_color="transparent", corner_radius=0)

        self.dev_list = ctk.CTkScrollableFrame(page, fg_color="transparent", corner_radius=0,
                                               scrollbar_button_color=BG, scrollbar_button_hover_color=LINE)
        self.dev_list.pack(fill="both", expand=True)
        self.empty_label = self.label(self.dev_list, "SEARCHING…  looking for AirPlay devices on the network", 11, MUTED,
                                      mono=True, wraplength=320, justify="left")
        self.empty_label.pack(anchor="w", pady=18)
        return page

    def _settings_page(self, root) -> ctk.CTkFrame:
        content = ctk.CTkFrame(root, fg_color="transparent", corner_radius=0)
        viewport = SettingsScrollFrame(content)
        pages = {}
        for name, build in (
            ("Playback", self._playback_settings),
            ("Latency", self._latency_settings),
            ("Startup", self._startup_settings),
            ("General", self._general_settings),
        ):
            page = ctk.CTkFrame(viewport, fg_color="transparent", corner_radius=0)
            build(page)
            pages[name] = page

        active = pages["Playback"]
        active.pack(fill="x", padx=16)

        def select(name: str) -> None:
            nonlocal active
            if pages[name] is active:
                return
            active.pack_forget()
            active = pages[name]
            active.pack(fill="x", padx=16)
            viewport.scroll_to_top()

        tabs = Choice(content, list(pages), command=select, font=self.font(12, weight="bold"))
        tabs.pack(fill="x", padx=16, pady=(0, 12))
        viewport.pack(fill="both", expand=True)
        return content

    def _settings_toggle(self, page, label: str, var: tk.BooleanVar, callback=None) -> None:
        row = ctk.CTkFrame(page, fg_color="transparent")
        row.pack(fill="x", pady=9)
        self.label(row, label, 13).pack(side="left")
        Toggle(row, variable=var, command=lambda: self.app._on_option(callback)).pack(side="right")
        self.rule(page)

    def _playback_settings(self, page) -> None:
        self._settings_toggle(page, "Mute this PC while streaming", self.app.mute_local, self.app._update_global_state)
        self._settings_toggle(page, "Reconnect after a drop", self.app.auto_reconnect)
        caprow = ctk.CTkFrame(page, fg_color="transparent")
        caprow.pack(fill="x", pady=9)
        self.label(caprow, "Capture source", 13).pack(side="left")
        self.text_button(caprow, "SND", open_sound_settings).pack(side="right")
        self.capture_label = self.label(
            caprow,
            "Waiting for an audio device…",
            10,
            MUTED,
            mono=True,
            anchor="e",
            width=250,
        )
        self.capture_label.pack(side="right", padx=(8, 8))
        self.capture_hint = self.label(
            page,
            "A virtual output adds latency and noise. Switch Windows sound settings to a physical speaker.",
            10,
            WARN,
            mono=True,
            anchor="w",
            justify="left",
            wraplength=400,
        )
        self.capture_hint.configure(cursor="hand2")
        self.capture_hint.bind("<Button-1>", lambda _event: open_sound_settings())
        self.rule(page)

    def _latency_settings(self, page) -> None:
        top = ctk.CTkFrame(page, fg_color="transparent")
        top.pack(fill="x", pady=(10, 0))
        self.label(top, "Buffer latency", 13).pack(side="left")
        self.label(top, " MS", 11, MUTED, mono=True).pack(side="right", anchor="s", pady=(0, 3))
        self.latency_label = self.label(top, "", 22, mono=True, weight="bold")
        self.latency_label.pack(side="right")
        self.preset = Choice(page, [*LATENCY_PRESETS, "Custom"], command=self.app._on_preset, font=self.font(12))
        self.preset.pack(fill="x", pady=(10, 0))
        self.latency_slider = self.slider(page, from_=MIN_LATENCY_MS, to=MAX_LATENCY_MS,
                                          command=lambda v: self.app._set_latency(v, 700))
        self.latency_slider.pack(fill="x", pady=(10, 2))
        scale = ctk.CTkFrame(page, fg_color="transparent")
        scale.pack(fill="x", pady=(0, 10))
        self.label(scale, f"{MIN_LATENCY_MS}", 9, MUTED, mono=True).pack(side="left")
        self.label(scale, f"{MAX_LATENCY_MS}", 9, MUTED, mono=True).pack(side="right")
        self.label(
            page,
            "Default 180 ms; below that the margin is thin and Wi-Fi jitter can drop the stream; 400-1000 ms if it stutters.",
            9,
            MUTED,
            mono=True,
            anchor="w",
            wraplength=400,
            justify="left",
        ).pack(fill="x", pady=(0, 10))
        self.rule(page)
        self.app._set_latency(self.app.latency_ms.get(), None)

    def _startup_settings(self, page) -> None:
        self._settings_toggle(page, "Reconnect to the last device", self.app.auto_connect)
        self._settings_toggle(page, "Start minimised to the tray", self.app.start_minimized)
        self._settings_toggle(page, "Launch at logon", self.app.autostart, self.app._on_autostart)

    def _general_settings(self, page) -> None:
        self.label(page, "Appearance", 13).pack(anchor="w", pady=(9, 0))
        mode = next((k for k, v in APPEARANCE.items() if v == self.app.settings.get("appearance", "dark")), "Dark")
        appearance = Choice(page, list(APPEARANCE), command=self.app._on_appearance, font=self.font(12))
        appearance.set(mode)
        appearance.pack(fill="x", pady=(10, 4))
        self.rule(page)
        sysrow = ctk.CTkFrame(page, fg_color="transparent")
        sysrow.pack(fill="x", pady=10)
        self.label(sysrow, "Data & logs", 13).pack(side="left")
        self.text_button(sysrow, "OPEN", lambda: self.app._open_folder(app_dir())).pack(side="right")
        self.text_button(sysrow, "LOG", lambda: self.app._open_folder(log_dir())).pack(
            side="right", padx=(0, 8)
        )
        self.rule(page)
        trayrow = ctk.CTkFrame(page, fg_color="transparent")
        trayrow.pack(fill="x", pady=10)
        self.label(trayrow, "Tray icon", 13).pack(side="left")
        self.text_button(trayrow, "TASKBAR", open_taskbar_settings).pack(side="right")
        self.tray_status = self.label(trayrow, "", 10, MUTED, mono=True, anchor="e")
        self.tray_status.pack(side="right", padx=(0, 8))
        self.rule(page)
        aboutrow = ctk.CTkFrame(page, fg_color="transparent")
        aboutrow.pack(fill="x", pady=10)
        self.label(aboutrow, "Version", 13).pack(side="left")
        self.text_button(aboutrow, APP_VERSION, self.app._show_about).pack(side="right")

    def add_row(self, r: Receiver) -> None:
        self.empty_label.pack_forget()
        row = ctk.CTkFrame(self.dev_list, fg_color="transparent")
        row.pack(fill="x", pady=(6, 0))
        line = ctk.CTkFrame(row, fg_color="transparent")
        line.pack(fill="x")
        line.grid_columnconfigure(1, weight=1)
        # Fixed columns so a long name cannot push the fader, the number, or the switch.
        name = self.label(line, ellipsize(r.name, 12), 14, weight="bold", anchor="w",
                          width=132, height=BTN_H)
        name.grid_propagate(False)
        name.grid(row=0, column=0, sticky="w")
        slider = self.slider(line, from_=0, to=100, command=lambda v, rr=r: self.app._on_volume(rr, v), snap=True)
        slider.set(r.volume)
        slider.grid(row=0, column=1, sticky="ew", padx=(10, 10))
        vol_label = self.label(line, f"{r.volume:03d}", 11, INK, mono=True, width=36, height=BTN_H, anchor="e")
        vol_label.grid_propagate(False)
        vol_label.grid(row=0, column=2, sticky="e", padx=(0, 8))
        toggle = Toggle(line, command=lambda rr=r: self.app._on_switch(rr))
        toggle.grid(row=0, column=3, sticky="e")
        ctk.CTkFrame(row, height=1, fg_color=LINE, corner_radius=0).pack(fill="x", pady=(6, 0))
        r.widgets = {
            "row": row,
            "switch": toggle,
            "vol_label": vol_label,
            "name": name,
            "fader": slider,
        }
        self.render(r)

    def remove_row(self, r: Receiver) -> None:
        """Drop a device that left the network, without leaking its widgets."""
        row = r.widgets.get("row")
        if row is not None:
            try:
                row.destroy()
            except Exception:
                logging.debug("remove device row", exc_info=True)
        fader = r.widgets.get("fader")
        if fader in self.faders:
            self.faders.remove(fader)
        r.widgets = {}

    def show_empty(self) -> None:
        self.empty_label.configure(
            text="NO DEVICE  Nothing found.\n"
            "Make sure the speaker is on and on the same network, or add it with + IP."
        )
        if not self.empty_label.winfo_manager():
            self.empty_label.pack(anchor="w", pady=18)

    def render(self, r: Receiver) -> None:
        if not r.widgets:
            return
        r.widgets["name"].configure(text=ellipsize(r.name, 12))
        r.widgets["switch"].set(r.want, r.state)

