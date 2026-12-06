from __future__ import annotations

import threading
import unittest
import uuid

from airrelay.platform_win import SingleInstance


class SingleInstanceTests(unittest.TestCase):
    @staticmethod
    def _names():
        # The quit event needs its own unique name too: defaulting it would
        # collide with a running AirRelay and let the test quit it.
        suffix = uuid.uuid4().hex
        return (
            rf"Local\AirRelay.Test.{suffix}",
            rf"Local\AirRelay.TestActivate.{suffix}",
            rf"Local\AirRelay.TestQuit.{suffix}",
        )

    def test_second_instance_signals_primary(self) -> None:
        mutex, event, quit_event = self._names()
        primary = SingleInstance(mutex, event, quit_event)
        secondary = SingleInstance(mutex, event, quit_event)
        called = threading.Event()
        try:
            self.assertFalse(primary.already_running)
            self.assertTrue(secondary.already_running)
            primary.start_listener(called.set)
            self.assertTrue(secondary.activate_existing())
            self.assertTrue(called.wait(2.0))
        finally:
            secondary.close()
            primary.close()

    def test_second_instance_requests_a_clean_quit(self) -> None:
        mutex, event, quit_event = self._names()
        primary = SingleInstance(mutex, event, quit_event)
        secondary = SingleInstance(mutex, event, quit_event)
        called = threading.Event()
        try:
            primary.start_listener(lambda: None, called.set)
            self.assertTrue(secondary.request_quit())
            self.assertTrue(called.wait(2.0))
        finally:
            secondary.close()
            primary.close()


if __name__ == "__main__":
    unittest.main()
