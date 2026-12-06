"""Startup must survive an unusable profile folder."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import main as main_module


class LoggingFallbackTests(unittest.TestCase):
    def test_an_unopenable_log_folder_does_not_stop_startup(self) -> None:
        """A log file that cannot be opened used to kill the process before the tray.

        The symptom was PyInstaller's "Unhandled exception in script" dialog with
        nothing in the log: setup_logging() raised on the very first line of main().
        """
        real_handler = main_module.RotatingFileHandler
        attempts = {"count": 0}

        def flaky(*args, **kwargs):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise PermissionError(13, "Permission denied")
            return real_handler(*args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(main_module, "log_dir", return_value=Path(tmp) / "profile"), patch.object(
                main_module, "RotatingFileHandler", flaky
            ):
                main_module.setup_logging()  # must not raise

        self.assertEqual(attempts["count"], 2, "the temp folder should be tried second")


if __name__ == "__main__":
    unittest.main()
