# -*- mode: python ; coding: utf-8 -*-
"""Windowed AirRelay build. Run it through build_release.ps1 at the repo root."""

import re
import tempfile
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

ASSETS = Path(SPECPATH).resolve()
ROOT = ASSETS.parent
SRC = ROOT / "src"


def _app_version() -> str:
    """Read APP_VERSION from the package: one source of truth for every version."""
    text = (SRC / "airrelay" / "config.py").read_text(encoding="utf-8")
    match = re.search(r'^APP_VERSION = "([^"]+)"', text, re.MULTILINE)
    if match is None:
        raise SystemExit("APP_VERSION not found in src/airrelay/config.py")
    return match.group(1)


def _write_version_info(version: str) -> str:
    """Generate the Windows version resource so it cannot drift from APP_VERSION."""
    parts = [int(part) for part in version.split(".")]
    parts += [0] * (4 - len(parts))
    numbers = ", ".join(str(part) for part in parts[:4])
    folder = Path(tempfile.mkdtemp(prefix="airrelay-version-"))
    path = folder / "version_info.txt"
    path.write_text(
        f"""VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=({numbers}),
    prodvers=({numbers}),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable(
        "040904B0",
        [
          StringStruct("CompanyName", "AirRelay"),
          StringStruct("FileDescription", "Windows system audio to AirPlay"),
          StringStruct("FileVersion", "{version}"),
          StringStruct("InternalName", "AirRelay"),
          StringStruct("LegalCopyright", "Personal learning and research use"),
          StringStruct("OriginalFilename", "AirRelay.exe"),
          StringStruct("ProductName", "AirRelay"),
          StringStruct("ProductVersion", "{version}")
        ]
      )
    ]),
    VarFileInfo([VarStruct("Translation", [1033, 1200])])
  ]
)
""",
        encoding="utf-8",
    )
    return str(path)

datas, binaries, hiddenimports = [], [], []
for package in ("customtkinter", "pyatv"):
    collected_datas, collected_binaries, collected_hidden = collect_all(package)
    datas += collected_datas
    binaries += collected_binaries
    hiddenimports += collected_hidden

hiddenimports += [
    "audioop",
    "PIL._tkinter_finder",
    "pyaudiowpatch",
    "pycaw.pycaw",
    "pystray._win32",
    "comtypes",
    "six",
    "six.moves",
]

a = Analysis(
    [str(SRC / "main.py")],
    pathex=[str(SRC)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # The UI only draws into memory and writes .ico files. None of these
        # codecs is ever opened, and _avif alone ships 7.5 MB of decoder.
        "PIL._avif",
        "PIL._webp",
        "PIL._imagingft",
        "PIL._imagingcms",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="AirRelay",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    icon=str(ASSETS / "airrelay.ico"),
    version=_write_version_info(_app_version()),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="AirRelay",
)
