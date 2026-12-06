"""The pairing keys must not sit on disk in plain text."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from pyatv.storage.file_storage import FileStorage

from airrelay.secure_storage import DpapiFileStorage, _dpapi


class DpapiTests(unittest.TestCase):
    def test_the_blob_round_trips(self) -> None:
        blob = _dpapi(b"pairing key", protect=True)
        self.assertNotEqual(blob, b"pairing key")
        self.assertEqual(_dpapi(blob, protect=False), b"pairing key")


class DpapiFileStorageTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_plaintext_file_is_encrypted_on_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pyatv.conf"
            loop = asyncio.get_running_loop()
            plain = FileStorage(str(path), loop)
            await plain.load()
            await plain.save()
            self.assertIn(b"devices", path.read_bytes())

            storage = DpapiFileStorage(str(path), loop)
            await storage.load()

            raw = path.read_bytes()
            self.assertTrue(raw.startswith(b"DPAPI1"))
            self.assertNotIn(b"devices", raw)

    async def test_an_encrypted_file_still_loads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pyatv.conf"
            loop = asyncio.get_running_loop()
            first = DpapiFileStorage(str(path), loop)
            await first.load()
            await first.save()

            second = DpapiFileStorage(str(path), loop)
            await second.load()
            self.assertEqual(sorted(dict(second)), sorted(dict(first)))

    async def test_saving_never_writes_plain_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pyatv.conf"
            loop = asyncio.get_running_loop()
            storage = DpapiFileStorage(str(path), loop)
            await storage.load()
            await storage.save()
            self.assertTrue(path.read_bytes().startswith(b"DPAPI1"))


if __name__ == "__main__":
    unittest.main()
