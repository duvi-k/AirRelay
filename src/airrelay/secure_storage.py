"""DPAPI-encrypted pyatv credential store.

pyatv writes the pairing keys as plain JSON (``pyatv.conf``) next to
``settings.json``. Those keys are enough to control the speakers, and a profile
copy, a backup or another local account could read them. DPAPI binds the blob
to the current Windows user; an existing plaintext file is migrated on first
load, so an upgrade keeps every pairing.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
from ctypes import wintypes
from pathlib import Path

from pyatv.storage.file_storage import FileStorage

_PREFIX = b"DPAPI1\n"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _dpapi(data: bytes, *, protect: bool) -> bytes:
    """Encrypt or decrypt with the current user's DPAPI key."""
    if not data:
        return b""
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    function = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    function.argtypes = [
        ctypes.POINTER(_DataBlob),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    function.restype = wintypes.BOOL

    buffer = ctypes.create_string_buffer(data, len(data))
    source = _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    result = _DataBlob()
    if not function(
        ctypes.byref(source), None, None, None, None,
        _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(result),
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.pbData, result.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(result.pbData, ctypes.c_void_p))


class DpapiFileStorage(FileStorage):
    """A pyatv FileStorage whose payload never sits on disk in plain text."""

    def __init__(self, filename: str, loop) -> None:
        super().__init__(filename, loop)
        self._plaintext = False

    async def load(self) -> None:
        self._plaintext = False
        await super().load()
        if self._plaintext:
            # Re-save immediately so an upgraded install stops leaving the
            # pairing keys readable.
            logging.info("encrypting %s with DPAPI", self._filename)
            await self._loop.run_in_executor(None, self._save_file, dict(self))

    def _read_file(self) -> str:
        raw = Path(self._filename).read_bytes()
        if raw.startswith(_PREFIX):
            return _dpapi(raw[len(_PREFIX):], protect=False).decode("utf-8")
        self._plaintext = True
        return raw.decode("utf-8")

    def _save_file(self, dumped: dict) -> None:
        payload = json.dumps(dumped).encode("utf-8")
        target = Path(self._filename)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_suffix(target.suffix + ".tmp")
        temp.write_bytes(_PREFIX + _dpapi(payload, protect=True))
        os.replace(temp, target)
