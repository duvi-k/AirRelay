from __future__ import annotations

import unittest
import uuid
from unittest.mock import Mock, patch

from PIL import Image
from pystray._util import win32

from airrelay import tray
from airrelay.tray import TrayIcon


class TrayIconTests(unittest.TestCase):
    @staticmethod
    def _icon() -> TrayIcon:
        # These tests do not create a native window. pystray keys its window
        # class on id(self), which Python can reuse between test cases.
        with patch.object(TrayIcon, "_register_class", return_value=1):
            icon = TrayIcon("AirRelay", Image.new("RGBA", (16, 16), (0, 0, 0, 0)), "AirRelay")
        icon._hwnd = 123
        return icon

    def test_add_that_reports_failure_is_verified_with_explorer(self) -> None:
        # Shell_NotifyIcon returns FALSE for a GUID Explorer already holds, so a
        # rejected-looking add must not send the app into no-tray mode.
        icon = self._icon()
        icon._shell_notify = Mock(return_value=False)

        with patch.object(tray, "lookup_tray_item", return_value={"exact": True, "preference": 0}):
            added = icon._message(win32.NIM_ADD, win32.NIF_TIP, szTip="AirRelay")

        self.assertTrue(added)
        self.assertTrue(icon.tray_added)
        self.assertFalse(icon.tray_add_failed)

    def test_unused_fallback_identity_is_deleted_after_a_successful_add(self) -> None:
        # A previous run that fell back to the per-executable GUID leaves a
        # second icon behind; dropping it keeps exactly one AirRelay icon.
        icon = self._icon()
        icon._shell_notify = Mock(return_value=True)

        icon._message(win32.NIM_ADD, win32.NIF_TIP, szTip="AirRelay")

        deletes = [
            call for call in icon._shell_notify.call_args_list
            if call.args[0] == win32.NIM_DELETE
        ]
        self.assertEqual(len(deletes), 1)
        self.assertEqual(deletes[0].args[2], tray._fallback_tray_guid_text())

    def test_tray_guid_is_stable_across_builds(self) -> None:
        with patch.object(tray, "_ISOLATED_INSTANCE", False):
            with patch.object(tray.sys, "executable", r"C:\Tools\AirRelay-A\AirRelay.exe"):
                first = tray._tray_guid_text()
            with patch.object(tray.sys, "executable", r"C:\Tools\AirRelay-B\AirRelay.exe"):
                second = tray._tray_guid_text()

        self.assertEqual(first, second)
        self.assertEqual(first, tray.STABLE_TRAY_GUID)
        uuid.UUID(first)

    def test_isolated_instance_gets_its_own_guid(self) -> None:
        with patch.object(tray, "_ISOLATED_INSTANCE", True):
            with patch.dict(tray.os.environ, {"AIRRELAY_INSTANCE_SUFFIX": "smoke"}):
                isolated = tray._tray_guid_text()
        self.assertNotEqual(isolated, tray.STABLE_TRAY_GUID)
        uuid.UUID(isolated)

    def test_occupied_guid_is_reclaimed_without_changing_identity(self) -> None:
        icon = self._icon()
        primary = icon.guid_text
        # add, delete+add reclaim, then the unused-fallback cleanup
        icon._shell_notify = Mock(side_effect=[False, False, True, True])

        added = icon._message(win32.NIM_ADD, win32.NIF_TIP, szTip="AirRelay")

        self.assertTrue(added)
        self.assertTrue(icon.tray_added)
        self.assertFalse(icon.using_fallback_guid)
        self.assertEqual(icon.guid_text, primary)
        adds = [
            call for call in icon._shell_notify.call_args_list
            if call.args[0] == win32.NIM_ADD
        ]
        self.assertEqual(len(adds), 2)
        self.assertEqual(icon._shell_notify.call_args_list[0].args[2], primary)
        self.assertEqual(icon._shell_notify.call_args_list[1].args[2], primary)
        self.assertEqual(icon._shell_notify.call_args_list[2].args[2], primary)

    def test_failed_reclaim_uses_process_local_identity(self) -> None:
        icon = self._icon()
        primary = icon.guid_text
        icon._shell_notify = Mock(side_effect=[False] * 9 + [True, True])
        sleep = patch.object(tray.time, "sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

        added = icon._message(win32.NIM_ADD, win32.NIF_TIP, szTip="AirRelay")

        self.assertTrue(added)
        self.assertTrue(icon.tray_added)
        self.assertTrue(icon.using_fallback_guid)
        self.assertNotEqual(icon.guid_text, primary)
        # The trailing delete drops the stable GUID this run did not take.
        self.assertEqual(
            [call.args[0] for call in icon._shell_notify.call_args_list],
            [win32.NIM_ADD] + [win32.NIM_DELETE, win32.NIM_ADD] * 4 + [win32.NIM_ADD]
            + [win32.NIM_DELETE],
        )
        self.assertEqual(icon._shell_notify.call_args_list[-1].args[2], primary)

    def test_failed_add_is_not_reported_as_visible(self) -> None:
        icon = self._icon()
        icon._shell_notify = Mock(return_value=False)

        with patch.object(tray, "lookup_tray_item", return_value={}):
            added = icon._message(win32.NIM_ADD, win32.NIF_TIP, szTip="AirRelay")

        self.assertFalse(added)
        self.assertFalse(icon.tray_added)
        self.assertTrue(icon.tray_add_failed)
        # First add + four reclaim attempts, each a delete and a re-add, then
        # the executable and window identity fallbacks.
        self.assertEqual(icon._shell_notify.call_count, 1 + 8 + 2)

    def test_window_identity_is_used_for_add_update_and_delete(self) -> None:
        icon = self._icon()
        with (
            patch.object(tray.time, "sleep"),
            patch.object(tray, "lookup_tray_item", return_value={}),
            patch.object(win32, "Shell_NotifyIcon", side_effect=[False] * 10 + [True] * 3) as notify,
        ):
            self.assertTrue(icon._message(win32.NIM_ADD, win32.NIF_TIP, szTip="AirRelay"))
            self.assertTrue(icon._message(win32.NIM_MODIFY, win32.NIF_TIP, szTip="AirRelay"))
            self.assertTrue(icon._message(win32.NIM_DELETE, 0))

        self.assertEqual(icon.guid_text, tray.WINDOW_TRAY_IDENTITY)
        self.assertFalse(icon.tray_added)
        for call in notify.call_args_list[-3:]:
            data = call.args[1]
            self.assertEqual(data.uID, tray.TRAY_ICON_ID)
            self.assertFalse(data.uFlags & win32.NIF_GUID)

    def test_visible_toolbar_is_detected_independently_of_preference(self) -> None:
        with patch.object(tray, "_ISOLATED_INSTANCE", False):
            with patch.object(tray, "_notify_toolbar", return_value=123):
                with patch.object(
                    tray,
                    "_tray_button_names",
                    return_value=["AirRelay", "ToDesk", "Volume", "Network"],
                ):
                    self.assertTrue(tray.tray_icon_is_visible())
                with patch.object(
                    tray,
                    "_tray_button_names",
                    return_value=["ToDesk", "Volume", "Network"],
                ):
                    self.assertFalse(tray.tray_icon_is_visible())

    @staticmethod
    def _streams(paths, preference: int = 0, tip: str = "AirRelay",
                 guid: str | None = None) -> bytes:
        if isinstance(paths, str):
            paths = [paths]
        header = bytearray(20)
        header[0:4] = (20).to_bytes(4, "little")
        header[12:16] = len(paths).to_bytes(4, "little")
        body = bytearray()
        for path in paths:
            record = bytearray(1640)
            text = tray._encode_rot13_utf16(path)[:528]
            record[:len(text)] = text
            record[528:532] = preference.to_bytes(4, "little")
            tip_bytes = tray._encode_rot13_utf16(tip)[:532]
            record[536:536 + len(tip_bytes)] = tip_bytes
            record[1068:1084] = uuid.UUID(guid or tray.STABLE_TRAY_GUID).bytes_le
            body += record
        return bytes(header + body)

    def test_one_callback_session_per_guid(self) -> None:
        # Rebuilding the ctypes trampolines for every lookup (twice a minute,
        # forever) leaked them; one session per GUID is reused instead.
        first = tray._tray_query(tray.STABLE_TRAY_GUID)
        second = tray._tray_query(tray.STABLE_TRAY_GUID)
        self.assertIs(first, second)

    def test_existing_record_is_marked_always_show(self) -> None:
        exe = r"C:\Tools\AirRelay\AirRelay.exe"
        updated = tray._ensure_tray_record(self._streams(exe), exe, tray.STABLE_TRAY_GUID)

        self.assertEqual(int.from_bytes(updated[12:16], "little"), 1)
        self.assertEqual(updated[20 + 528:20 + 532], (2).to_bytes(4, "little"))

    def test_new_executable_replaces_the_stale_claim(self) -> None:
        # Appending instead of replacing is what left ~25 records claiming one
        # GUID, after which Explorer refused the icon with ERROR_ACCESS_DENIED.
        old = r"C:\Tools\AirRelay-1.0.4\AirRelay.exe"
        new = r"C:\Tools\AirRelay-1.0.5\AirRelay.exe"
        updated = tray._ensure_tray_record(self._streams(old), new, tray.STABLE_TRAY_GUID)

        self.assertEqual(int.from_bytes(updated[12:16], "little"), 1)
        record = updated[20:20 + 1640]
        self.assertEqual(tray._decode_rot13_utf16(record[:528]), new)
        self.assertEqual(record[528], 2)
        self.assertEqual(record[1068:1084], uuid.UUID(tray.STABLE_TRAY_GUID).bytes_le)

    def test_duplicate_records_for_one_executable_are_collapsed(self) -> None:
        exe = r"C:\Tools\AirRelay\AirRelay.exe"
        blob = self._streams([exe, exe, exe])
        updated = tray._ensure_tray_record(blob, exe, tray.STABLE_TRAY_GUID)

        self.assertEqual(int.from_bytes(updated[12:16], "little"), 1)

    def test_window_identity_record_keeps_its_placement(self) -> None:
        exe = r"C:\Tools\AirRelay\AirRelay.exe"
        window_record = self._streams(exe, preference=1, guid=tray.WINDOW_TRAY_IDENTITY)
        stable_record = self._streams(exe)
        header = window_record[:12] + (2).to_bytes(4, "little") + window_record[16:20]
        updated = tray._ensure_tray_record(header + window_record[20:] + stable_record[20:],
                                           exe, tray.STABLE_TRAY_GUID)

        self.assertEqual(updated[:20 + 1640], header + window_record[20:])
        self.assertEqual(updated[20 + 1640 + 528], 2)

    def test_records_of_other_applications_are_kept(self) -> None:
        other = self._streams(
            r"C:\Tools\Other.exe", tip="OtherApp", guid="{11111111-2222-3333-4444-555555555555}"
        )
        stale = self._streams(r"C:\Tools\AirRelay-1.0.4\AirRelay.exe")
        # Splice the two single-record blobs into one.
        blob = other[:20] + other[20:] + stale[20:]
        blob = blob[:12] + (2).to_bytes(4, "little") + blob[16:]

        updated = tray._ensure_tray_record(blob, r"C:\Tools\AirRelay.exe", tray.STABLE_TRAY_GUID)

        self.assertEqual(int.from_bytes(updated[12:16], "little"), 2)
        self.assertEqual(updated[20:20 + 1640], blob[20:20 + 1640])
        self.assertEqual(tray._decode_rot13_utf16(updated[20 + 1640:20 + 1640 + 528]),
                         r"C:\Tools\AirRelay.exe")

    def test_blob_without_airrelay_record_is_left_alone(self) -> None:
        blob = self._streams(r"C:\Tools\Other.exe", tip="OtherApp",
                             guid="{11111111-2222-3333-4444-555555555555}")
        self.assertEqual(blob, tray._ensure_tray_record(blob, r"C:\Tools\AirRelay.exe", tray.STABLE_TRAY_GUID))

    def test_program_files_path_is_stored_as_the_known_folder_guid(self) -> None:
        # Explorer keeps "{6D80...}\AirRelay\AirRelay.exe", not the literal path,
        # so writing the literal one left installed builds without "always show".
        with patch.dict(
            tray.os.environ, {"ProgramFiles": r"C:\Program Files", "ProgramFiles(x86)": ""}
        ):
            self.assertEqual(
                tray._explorer_exe_name(r"C:\Program Files\AirRelay\AirRelay.exe"),
                rf"{tray.FOLDER_PROGRAM_FILES}\AirRelay\AirRelay.exe",
            )
            self.assertEqual(
                tray._explorer_exe_name(r"C:\Tools\AirRelay\AirRelay.exe").casefold(),
                r"c:\tools\airrelay\airrelay.exe",
            )


if __name__ == "__main__":
    unittest.main()
