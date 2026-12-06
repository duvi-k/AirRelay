"""Custom Tk widgets: scope, fader, toggle, dialogs."""

from __future__ import annotations

import array
import time
import tkinter as tk

import customtkinter as ctk
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageTk

from airrelay import APP_NAME
from airrelay.platform_win import work_area
from airrelay.theme import (
    ACCENT,
    ACCENT_HOVER,
    BAYER8,
    BG,
    BTN_FONT,
    BTN_H,
    BTN_W,
    ERR,
    HOVER,
    INK,
    LINE,
    LINE_STRONG,
    MONO,
    MUTED,
    ON_ACCENT,
    SCOPE_RGB,
    SILENCE_PEAK,
    STATE_TEXT,
    WARN,
)

BIN_LUT = [0] + [255] * 255
GLOW_LUT = [min(255, int(v * 1.9)) for v in range(256)]
DECAY_LUT = [int(v * 0.55) for v in range(256)]


def ellipsize(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


# 5x7 dot-matrix glyphs, one int per row, bit 0x10 = leftmost column.
GLYPHS_5X7 = {
    "0": (0x0E, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0E), "1": (0x04, 0x0C, 0x04, 0x04, 0x04, 0x04, 0x0E),
    "2": (0x0E, 0x11, 0x01, 0x02, 0x04, 0x08, 0x1F), "3": (0x1F, 0x02, 0x04, 0x02, 0x01, 0x11, 0x0E),
    "4": (0x02, 0x06, 0x0A, 0x12, 0x1F, 0x02, 0x02), "5": (0x1F, 0x10, 0x1E, 0x01, 0x01, 0x11, 0x0E),
    "6": (0x06, 0x08, 0x10, 0x1E, 0x11, 0x11, 0x0E), "7": (0x1F, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08),
    "8": (0x0E, 0x11, 0x11, 0x0E, 0x11, 0x11, 0x0E), "9": (0x0E, 0x11, 0x11, 0x0F, 0x01, 0x02, 0x0C),
    "A": (0x0E, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11), "B": (0x1E, 0x11, 0x11, 0x1E, 0x11, 0x11, 0x1E),
    "C": (0x0E, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0E), "D": (0x1C, 0x12, 0x11, 0x11, 0x11, 0x12, 0x1C),
    "E": (0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x1F), "F": (0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x10),
    "G": (0x0E, 0x11, 0x10, 0x17, 0x11, 0x11, 0x0F), "H": (0x11, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11),
    "I": (0x0E, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0E), "J": (0x07, 0x02, 0x02, 0x02, 0x02, 0x12, 0x0C),
    "K": (0x11, 0x12, 0x14, 0x18, 0x14, 0x12, 0x11), "L": (0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x1F),
    "M": (0x11, 0x1B, 0x15, 0x15, 0x11, 0x11, 0x11), "N": (0x11, 0x11, 0x19, 0x15, 0x13, 0x11, 0x11),
    "O": (0x0E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E), "P": (0x1E, 0x11, 0x11, 0x1E, 0x10, 0x10, 0x10),
    "Q": (0x0E, 0x11, 0x11, 0x11, 0x15, 0x12, 0x0D), "R": (0x1E, 0x11, 0x11, 0x1E, 0x14, 0x12, 0x11),
    "S": (0x0F, 0x10, 0x10, 0x0E, 0x01, 0x01, 0x1E), "T": (0x1F, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04),
    "U": (0x11, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E), "V": (0x11, 0x11, 0x11, 0x11, 0x11, 0x0A, 0x04),
    "W": (0x11, 0x11, 0x11, 0x15, 0x15, 0x15, 0x0A), "X": (0x11, 0x11, 0x0A, 0x04, 0x0A, 0x11, 0x11),
    "Y": (0x11, 0x11, 0x11, 0x0A, 0x04, 0x04, 0x04), "Z": (0x1F, 0x01, 0x02, 0x04, 0x08, 0x10, 0x1F),
    " ": (0,) * 7, ".": (0, 0, 0, 0, 0, 0x0C, 0x0C), ":": (0, 0x0C, 0x0C, 0, 0x0C, 0x0C, 0),
    "/": (0x01, 0x01, 0x02, 0x04, 0x08, 0x10, 0x10), "+": (0, 0x04, 0x04, 0x1F, 0x04, 0x04, 0),
    "-": (0, 0, 0, 0x1F, 0, 0, 0), "×": (0, 0x11, 0x0A, 0x04, 0x0A, 0x11, 0),
    "●": (0, 0x0E, 0x1F, 0x1F, 0x1F, 0x0E, 0), "○": (0, 0x0E, 0x11, 0x11, 0x11, 0x0E, 0),
    "◐": (0, 0x0E, 0x1D, 0x1D, 0x1D, 0x0E, 0), "■": (0, 0x1F, 0x1F, 0x1F, 0x1F, 0x1F, 0),
}


class PixelFont:
    """Fixed-pitch 5x7 bitmap font: every glyph gets a 1-dot gap, so nothing ever touches."""

    def __init__(self, scale: int = 1) -> None:
        self.scale = scale
        self.advance = 6 * scale
        self.height = 7 * scale
        self._cache: dict[str, Image.Image] = {}

    def _glyph(self, ch: str) -> Image.Image:
        if ch not in self._cache:
            img = Image.new("L", (5, 7), 0)
            for y, bits in enumerate(GLYPHS_5X7.get(ch.upper(), GLYPHS_5X7[" "])):
                for x in range(5):
                    if bits & (0x10 >> x):
                        img.putpixel((x, y), 255)
            self._cache[ch] = img.resize((5 * self.scale, 7 * self.scale), Image.Resampling.NEAREST)
        return self._cache[ch]

    def width(self, text: str) -> int:
        return len(text) * self.advance - self.scale

    def draw(self, img: Image.Image, x: int, y: int, text: str) -> None:
        for i, ch in enumerate(text):
            glyph = self._glyph(ch)
            img.paste(255, (x + i * self.advance, y, x + i * self.advance + glyph.width, y + glyph.height), glyph)


class Scope:
    """1-bit ordered-dither oscilloscope: phosphor glow + persistence + scanlines + pixel HUD."""

    W, H = 368, 168  # logical size, matches the panel's 16 px content inset

    def __init__(self, parent, app) -> None:
        self.app = app
        s = ctk.ScalingTracker.get_window_scaling(parent.winfo_toplevel())
        self.cell = max(2, round(1.7 * s))
        self.lw, self.lh = int(self.W * s) // self.cell, int(self.H * s) // self.cell
        self.w, self.h = self.lw * self.cell, self.lh * self.cell
        self.canvas = tk.Canvas(parent, width=self.w, height=self.h, highlightthickness=0, bd=0)
        self.photo = ImageTk.PhotoImage("RGB", (self.w, self.h))
        self.canvas.create_image(0, 0, anchor="nw", image=self.photo)

        self.tile = Image.new("L", (8, 8))
        self.tile.putdata([int((v + 0.5) * 255 / 64) for v in BAYER8])
        self.bayer = self._make_bayer()
        self.scan = self._make_scan()
        self.font = PixelFont(scale=max(1, round(self.lh / 120)))
        self.axes, self.grid = self._make_axes()
        self.prev = Image.new("L", (self.lw, self.lh), 0)
        self.canvas.bind("<Configure>", self._on_configure)
        self.gain = 2.0
        self.names: list[str] = []
        self.linking = False
        self.latency = 0
        self.live_since: float | None = None

    def _make_bayer(self) -> Image.Image:
        img = Image.new("L", (self.lw, self.lh))
        for y in range(0, self.lh, 8):
            for x in range(0, self.lw, 8):
                img.paste(self.tile, (x, y))
        return img

    def _make_scan(self) -> Image.Image:
        img = Image.new("L", (self.lw, self.lh), 255)
        sd = ImageDraw.Draw(img)
        for y in range(1, self.lh, 2):
            sd.line([(0, y), (self.lw, y)], fill=150)
        return img

    def _on_configure(self, event) -> None:
        """Refit the raster to the packed width so the HUD brackets share the panel's 16 px grid."""
        lw = max(16, event.width // self.cell)
        if lw == self.lw:
            return
        self.lw, self.w = lw, lw * self.cell
        self.bayer = self._make_bayer()
        self.scan = self._make_scan()
        self.axes, self.grid = self._make_axes()
        self.prev = Image.new("L", (self.lw, self.lh), 0)
        self.photo = ImageTk.PhotoImage("RGB", (self.w, self.h))
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, anchor="nw", image=self.photo)

    def _make_axes(self) -> tuple[Image.Image, Image.Image]:
        """Binary (never dithered) graticule on an exact grid: (ink layer, dim layer).

        Axis dots every 2 px; the 10 divisions are a whole multiple of that and centred, so every
        dot, tick and grid point lands on the same rhythm.
        """
        lw, lh, m = self.lw, self.lh, 3
        ink, dim = Image.new("L", (lw, lh), 0), Image.new("L", (lw, lh), 0)
        di, dd = ImageDraw.Draw(ink), ImageDraw.Draw(dim)
        arm = max(5, lw // 24)
        for cx, cy, dx, dy in ((m, m, 1, 1), (lw - 1 - m, m, -1, 1), (m, lh - 1 - m, 1, -1),
                               (lw - 1 - m, lh - 1 - m, -1, -1)):
            di.line([(cx, cy), (cx + dx * arm, cy)], fill=255)
            di.line([(cx, cy), (cx, cy + dy * arm)], fill=255)
        mid = lh // 2
        pitch = 2
        div = (lw - 2 * (m + 4)) // 10 // (2 * pitch) * (2 * pitch)  # even multiple of the dot pitch
        x0 = (lw - 10 * div) // 2
        for x in range(x0, x0 + 10 * div + 1, pitch):
            dd.point((x, mid), fill=255)
        y_reach = (mid - m - arm - 4) // (2 * pitch) * (2 * pitch)
        for i in range(11):
            x = x0 + i * div
            di.line([(x, mid - 2), (x, mid + 2)], fill=255)
            if 0 < i < 10:
                for y in range(mid - y_reach, mid + y_reach + 1, 2 * pitch):
                    if abs(y - mid) > 2:
                        dd.point((x, y), fill=255)
        return ink, dim

    def set_content(self, names: list[str], latency: int, linking: bool = False) -> None:
        if names and not self.names:
            self.live_since = time.monotonic()
        elif not names:
            self.live_since = None
        self.names, self.latency, self.linking = names, latency, linking and not names

    def _wave_points(self, samples: bytes, fresh: bool) -> list[tuple[float, float]]:
        lw, mid, amp = self.lw, self.lh / 2, self.lh * 0.3
        flat = [(0.0, mid), (float(lw - 1), mid)]
        # No stream, no new audio (WASAPI stops delivering during silence) -> still flat line.
        if not (self.names and fresh and len(samples) >= 512):
            return flat
        arr = array.array("h")
        arr.frombytes(samples[: len(samples) // 2 * 2])
        n = len(arr)
        span = min(n // 2, 900)
        # Rising zero-crossing trigger keeps the trace steady, like a real scope.
        start = next((i for i in range(1, n - span) if arr[i - 1] < 0 <= arr[i]), 0)
        window = arr[start : start + span]
        peak = max(max(window), -min(window), 1) / 32768
        if peak < SILENCE_PEAK:  # digital silence / noise floor: don't let auto-gain magnify it
            return flat
        self.gain += (min(6.0, 0.85 / max(peak, 0.04)) - self.gain) * 0.12
        return [(x, mid - max(-1.0, min(1.0, window[x * span // lw] / 32768 * self.gain)) * amp)
                for x in range(lw)]

    def _hud(self, live: bool) -> tuple[Image.Image, Image.Image]:
        lw, lh, f = self.lw, self.lh, self.font
        ink = self.axes.copy()
        accent = Image.new("L", (lw, lh), 0)
        # Sit inside the corner brackets (drawn at inset 3), well clear of both arms.
        pad, pad_y = 3 + 7 * f.scale, 3 + 5 * f.scale
        top, bottom = pad_y, lh - pad_y - f.height

        def right(img, text, y):
            f.draw(img, lw - pad - f.width(text), y, text)

        f.draw(ink, pad, top, "PCM 44.1K/16")
        f.draw(ink, pad, bottom, f"LAT {self.latency:04d}MS")
        if live:
            blink = int(time.monotonic() * 2) % 2 == 0
            right(accent, ("● " if blink else "  ") + f"LIVE ×{len(self.names)}", top)
            secs = int(time.monotonic() - (self.live_since or time.monotonic()))
            right(ink, f"T+{secs // 3600:02d}:{secs // 60 % 60:02d}:{secs % 60:02d}", bottom)
        elif self.linking:
            dots = "." * (int(time.monotonic() * 3) % 4)
            right(accent, f"◐ LINKING{dots:<3}", top)
            right(ink, "HANDSHAKE", bottom)
        else:
            right(ink, "○ STANDBY", top)
            right(ink, "NO SIGNAL", bottom)
        return ink, accent

    def tick(self, samples: bytes, fresh: bool) -> None:
        live = bool(self.names)
        core = Image.new("L", (self.lw, self.lh), 0)
        points = self._wave_points(samples, fresh)
        ImageDraw.Draw(core).line(points, fill=255, width=1)
        # Only the halo (glow + persistence) is scanlined and dithered; the trace itself stays solid.
        # A flat (silent) trace gets no new glow, so it settles into one clean solid line.
        trail = self.prev.point(DECAY_LUT)
        halo = trail if len(points) == 2 else ImageChops.lighter(
            core.filter(ImageFilter.GaussianBlur(1.2)).point(GLOW_LUT), trail)
        self.prev = ImageChops.lighter(core, halo)
        halo = ImageChops.subtract(ImageChops.multiply(halo, self.scan), self.bayer).point(BIN_LUT)
        wave = ImageChops.lighter(core.point(BIN_LUT), halo)
        ink, accent = self._hud(live)
        pal = SCOPE_RGB["Dark" if ctk.get_appearance_mode() == "Dark" else "Light"]
        box = (0, 0, self.lw, self.lh)
        frame = Image.new("RGB", (self.lw, self.lh), pal["bg"])
        frame.paste(pal["muted"], box, self.grid)
        frame.paste(pal["accent"] if live else pal["muted"], box, wave)
        frame.paste(pal["ink"], box, ink)
        frame.paste(pal["accent"], box, accent)
        self.photo.paste(frame.resize((self.w, self.h), Image.Resampling.NEAREST))
        red, green, blue = pal["bg"]
        self.canvas.configure(bg=f"#{red:02x}{green:02x}{blue:02x}")


class PanelWindow(ctk.CTkToplevel):
    """Captionless popup: CTk's titlebar pass would rescale and reshow it, skewing the geometry."""

    _deactivate_windows_window_header_manipulation = True


class Toggle(ctk.CTkButton):
    """Hard-edged ■ ON / □ OFF switch."""

    def __init__(self, parent, variable: tk.BooleanVar | None = None, command=None) -> None:
        super().__init__(parent, text="", width=BTN_W, height=BTN_H, corner_radius=0, border_width=1,
                         font=BTN_FONT, command=self._click)
        self._var, self._cmd = variable, command
        self._on = bool(variable.get()) if variable is not None else False
        self._state = "idle"
        self._status = False
        self._look = None
        # A transparent fill plus the "□ OFF" fallback glyph lets the frame grow
        # whenever the label is reconfigured. Pin the size and paint OFF on BG.
        self.grid_propagate(False)
        self._paint()

    def _click(self) -> None:
        self.set(not self._on)
        if self._var is not None:
            self._var.set(self._on)
        if self._cmd:
            self._cmd()
        if self._var is not None and self._on != self._var.get():
            self.set(self._var.get())

    def set(self, on: bool, state: str | None = None) -> None:
        self._on = bool(on)
        if state is not None:
            self._state = state
            self._status = True
        self._paint()

    def get(self) -> bool:
        return self._on

    def _paint(self) -> None:
        if not self._on:
            if self._status and self._state == "error":
                look = ("× FAULT", BG, HOVER, ERR, ERR)
            else:
                look = ("□ OFF", BG, HOVER, MUTED, LINE_STRONG)
        elif self._status and self._state != "streaming":
            code, _text, color = STATE_TEXT.get(self._state, STATE_TEXT["connecting"])
            if self._state == "idle":
                code, color = "ON", WARN
            look = (f"■ {code}", BG, HOVER, color, color)
        else:
            look = ("■ ON", ACCENT, ACCENT_HOVER, ON_ACCENT, ACCENT)
        if look == self._look:
            return
        self._look = look
        text, fg, hover, ink, border = look
        self.configure(text=text, fg_color=fg, hover_color=hover, text_color=ink, border_color=border)
        scale = self._get_widget_scaling()
        tk.Frame.configure(self, width=int(BTN_W * scale), height=int(BTN_H * scale))
        if self._text_label is not None:
            self._text_label.configure(borderwidth=0)


def pick(color: tuple[str, str]) -> str:
    return color[1] if ctk.get_appearance_mode() == "Dark" else color[0]


class Fader(tk.Canvas):
    """Hairline fader with ruler ticks and a square knob (CTkSlider can't do hard edges cleanly)."""

    SNAP_PX = 6  # logical px: how close to a tick the knob must be to snap onto it

    def __init__(self, parent, root, from_: float, to: float, command=None, height: int = 20,
                 snap: bool = False) -> None:
        self.s = ctk.ScalingTracker.get_window_scaling(root)
        # Tk canvases request 378 px by default; that widens the whole panel past PANEL_W.
        # Ask for 1 px and let pack/grid stretch the fader instead.
        super().__init__(parent, width=1, height=int(height * self.s), highlightthickness=0, bd=0,
                         cursor="hand2")
        self.from_, self.to, self.command, self.value = from_, to, command, from_
        self.hover = False
        self.snap = snap
        self.snapped: int | None = None  # index of the tick the knob is currently snapped to
        self.bind("<Configure>", lambda _e: self.redraw())
        self.bind("<Button-1>", self._drag)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Enter>", lambda _e: self._set_hover(True))
        self.bind("<Leave>", lambda _e: self._set_hover(False))

    def _geom(self) -> tuple[int, int, float]:
        w, h = self.winfo_width(), self.winfo_height()
        pad = int(4 * self.s)
        return w, h, pad

    def _set_hover(self, on: bool) -> None:
        self.hover = on
        self.redraw()

    def redraw(self) -> None:
        w, h, pad = self._geom()
        if w <= 2 * pad:
            return
        self.delete("all")
        self.configure(bg=pick(BG))
        y, lw = h / 2, max(1, round(2 * self.s))
        frac = (self.value - self.from_) / (self.to - self.from_)
        x = pad + (w - 2 * pad) * frac
        for i in range(11):
            tx = pad + (w - 2 * pad) * i / 10
            if i == self.snapped:
                self.create_line(tx, y - lw - int(7 * self.s), tx, y - lw, fill=pick(ACCENT), width=lw)
                continue
            t = int((4 if i % 5 == 0 else 2) * self.s)
            self.create_line(tx, y - lw - t, tx, y - lw, fill=pick(LINE_STRONG))
        self.create_line(pad, y, w - pad, y, fill=pick(LINE), width=lw)
        self.create_line(pad, y, x, y, fill=pick(INK), width=lw)
        kw, kh = 3 * self.s, 6 * self.s
        self.create_rectangle(x - kw, y - kh, x + kw, y + kh, width=0,
                              fill=pick(ACCENT if self.hover else INK))

    def _drag(self, event) -> None:
        w, _h, pad = self._geom()
        span = max(1, w - 2 * pad)
        frac = min(1.0, max(0.0, (event.x - pad) / span))
        self.snapped = None
        shift = event.state & 0x0001  # hold Shift for fine control without snapping
        if self.snap and not shift:
            i = round(frac * 10)
            if abs(pad + span * i / 10 - event.x) <= self.SNAP_PX * self.s:
                self.snapped, frac = i, i / 10
        self.set(self.from_ + frac * (self.to - self.from_))
        if self.command:
            self.command(self.value)

    def _release(self, _event) -> None:
        if self.snapped is not None:
            self.snapped = None
            self.redraw()

    def set(self, value: float) -> None:
        self.value = min(self.to, max(self.from_, value))
        self.redraw()

    def get(self) -> float:
        return self.value


class Choice(ctk.CTkFrame):
    """Segmented selector with an inverted selected cell."""

    def __init__(self, parent, values: list[str], command=None, height: int = BTN_H, font=None) -> None:
        super().__init__(parent, fg_color=LINE_STRONG, bg_color=LINE_STRONG, corner_radius=0, border_width=0)
        self._cmd, self._value, self._buttons = command, None, {}
        for i, v in enumerate(values):
            # Fill odd-sized cells too. A spare canvas pixel would widen the shared divider.
            b = ctk.CTkButton(self, text=v, width=1, height=height, corner_radius=0, border_width=0, font=font,
                              round_width_to_even_numbers=False, round_height_to_even_numbers=False,
                              hover_color=HOVER, command=lambda v=v: self._click(v))
            b.grid(row=0, column=i, sticky="ew", padx=(1 if i == 0 else 0, 1), pady=1)
            self.columnconfigure(i, weight=1, uniform="choice")
            self._buttons[v] = b
        self.set(values[0])

    def _click(self, value: str) -> None:
        self.set(value)
        if self._cmd:
            self._cmd(value)

    def set(self, value: str) -> None:
        if value == self._value:
            return
        self._value = value
        for v, b in self._buttons.items():
            selected = v == value
            fill = INK if selected else BG
            b.configure(fg_color=fill, bg_color=fill, text_color=BG if selected else MUTED,
                        hover_color=INK if selected else HOVER)

    def get(self) -> str | None:
        return self._value


class RetroDialog(ctk.CTkToplevel):
    """Modal dialog in the app's own style (replaces CTkInputDialog / native messagebox)."""

    def __init__(self, app, code: str, message: str, entry: str | None = None,
                 ok: str = "OK", cancel: str | None = "CANCEL", validate=None) -> None:
        self._app = app
        settings = getattr(app, "settings_win", None)
        if settings is not None and settings.state() != "withdrawn":
            parent, transient = settings, True
        elif app.panel.state() != "withdrawn":
            parent, transient = app.panel, True
        else:
            parent, transient = app.root, False
        super().__init__(parent)
        self.result = None
        self._validate = validate
        self.title(APP_NAME)
        self.configure(fg_color=BG)
        self.resizable(False, False)
        if transient:
            self.transient(parent)
        self.attributes("-topmost", True)
        if app.ico_path:
            # CTkToplevel applies its own default icon ~200 ms after creation; override it afterwards.
            self.after(250, lambda: self.iconbitmap(app.ico_path))

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=22, pady=(18, 16))
        app.label(body, code, 10, MUTED, mono=True).pack(anchor="w")
        ctk.CTkFrame(body, height=1, fg_color=LINE, corner_radius=0).pack(fill="x", pady=(6, 12))
        app.label(body, message, 13, wraplength=340, justify="left").pack(anchor="w")
        self.entry = None
        if entry is not None:
            self.entry = ctk.CTkEntry(body, width=340, height=34, corner_radius=0, border_width=1,
                                      border_color=LINE_STRONG, fg_color=BG, text_color=INK,
                                      font=(MONO, 14), placeholder_text=entry, placeholder_text_color=MUTED)
            self.entry.pack(fill="x", pady=(12, 0))
            self.entry.bind("<Return>", self._ok)
        self.error = app.label(body, "", 10, ERR, mono=True, anchor="w")
        self.error.pack(fill="x", pady=(6, 10))

        buttons = ctk.CTkFrame(body, fg_color="transparent")
        buttons.pack(fill="x")
        ctk.CTkButton(buttons, text=f"■ {ok}", width=BTN_W, height=BTN_H, corner_radius=0, border_width=1,
                      border_color=ACCENT, fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color=ON_ACCENT,
                      font=BTN_FONT, command=self._ok).pack(side="right")
        if cancel:
            app.text_button(buttons, cancel, self.destroy).pack(side="right", padx=(0, 8))
        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<Return>", self._ok)

        self.update_idletasks()
        try:
            origin = (parent.winfo_rootx(), parent.winfo_rooty())
        except Exception:
            origin = None
        left, top, right, bottom = work_area(origin)
        x = left + (right - left - self.winfo_reqwidth()) // 2
        y = top + (bottom - top - self.winfo_reqheight()) // 3
        tk.Toplevel.wm_geometry(self, f"+{max(left, x)}+{max(top, y)}")  # physical px, bypass CTk scaling
        self.after(50, self._focus)

    def _focus(self) -> None:
        try:
            self.grab_set()
        except tk.TclError:
            pass
        (self.entry or self).focus_force()

    def _ok(self, _event=None) -> None:
        value = self.entry.get().strip() if self.entry is not None else True
        message = self._validate(value) if self._validate else None
        if message:
            self.error.configure(text=message)
            return
        self.result = value
        self.destroy()

    def show(self):
        self._app._modal += 1  # keep the tray popup up while this dialog is open
        try:
            self.wait_window()
            return self.result
        finally:
            self._app._modal -= 1
