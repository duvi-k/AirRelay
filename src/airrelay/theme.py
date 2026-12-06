"""Palette, fonts and layout constants."""

BG = ("#ebe9e1", "#0b0b0a")
INK = ("#151513", "#e8e5da")
MUTED = ("#85827a", "#77746b")
LINE = ("#d3d0c6", "#22211e")
LINE_STRONG = ("#a9a69c", "#3a3934")
HOVER = ("#dfddd4", "#171715")
ACCENT = ("#ff4f1f", "#ff5a1f")
ACCENT_HOVER = ("#e8441a", "#ff7444")
ON_ACCENT = ("#151513", "#0b0b0a")
WARN = ("#c98a00", "#ffb000")
ERR = ("#d4342a", "#ff453a")
SCOPE_RGB = {
    "Dark": {"bg": (11, 11, 10), "ink": (232, 229, 218), "muted": (96, 94, 87), "accent": (255, 90, 31)},
    "Light": {"bg": (235, 233, 225), "ink": (21, 21, 19), "muted": (150, 147, 138), "accent": (255, 79, 31)},
}
FONT = "Segoe UI"
MONO = "Consolas"
APPEARANCE = {"Dark": "dark", "Light": "light", "System": "system"}
# Every button (toggles, actions, dialog buttons) shares one size and font.
BTN_W, BTN_H = 84, 28
PANEL_W, PANEL_H = 400, 520
BTN_FONT = (MONO, 11, "bold")
SILENCE_PEAK = 0.002  # ~ -54 dBFS
# Standard 8x8 Bayer matrix for ordered dithering.
BAYER8 = [
    0, 32, 8, 40, 2, 34, 10, 42, 48, 16, 56, 24, 50, 18, 58, 26,
    12, 44, 4, 36, 14, 46, 6, 38, 60, 28, 52, 20, 62, 30, 54, 22,
    3, 35, 11, 43, 1, 33, 9, 41, 51, 19, 59, 27, 49, 17, 57, 25,
    15, 47, 7, 39, 13, 45, 5, 37, 63, 31, 55, 23, 61, 29, 53, 21,
]
STATE_TEXT = {
    # state: (code, label, color)
    "idle": ("IDLE", "Not connected", MUTED),
    "connecting": ("LINK", "Connecting", WARN),
    "streaming": ("LIVE", "Streaming", ACCENT),
    "reconnecting": ("RETRY", "Reconnecting", WARN),
    "error": ("FAULT", "Failed", ERR),
    "pairing": ("PAIR", "Pairing", WARN),
}
