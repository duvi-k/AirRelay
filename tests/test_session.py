from __future__ import annotations

import unittest

from airrelay.config import DEFAULT_LATENCY_MS
from airrelay.session import (
    LOW_LATENCY_GRACE_S,
    low_latency_failed,
    next_low_latency_action,
    retry_delay,
)


class RetryDelayTests(unittest.TestCase):
    def test_setup_timeouts_back_off_further_than_played_sessions(self) -> None:
        setup = [retry_delay(True, attempt) for attempt in range(8)]
        played = [retry_delay(False, attempt) for attempt in range(8)]

        self.assertEqual(setup[:6], [2, 5, 8, 11, 14, 17])
        self.assertEqual(played[:5], [1, 3, 5, 7, 9])
        # A wedged receiver is not hammered and a normal drop recovers quickly.
        self.assertEqual(setup[-1], 20)
        self.assertEqual(played[-1], 10)


class LowLatencyPolicyTests(unittest.TestCase):
    def test_only_a_short_session_at_low_latency_blames_the_setting(self) -> None:
        self.assertTrue(low_latency_failed(DEFAULT_LATENCY_MS - 1, LOW_LATENCY_GRACE_S - 1))
        self.assertFalse(low_latency_failed(DEFAULT_LATENCY_MS, 1.0))
        self.assertFalse(low_latency_failed(DEFAULT_LATENCY_MS - 1, LOW_LATENCY_GRACE_S))

    def test_first_early_failure_retries_and_the_second_restores_the_default(self) -> None:
        action, failures = next_low_latency_action(0, 92, 3.0)
        self.assertEqual((action, failures), ("retry", 1))

        action, failures = next_low_latency_action(failures, 92, 3.0)
        self.assertEqual((action, failures), ("restore", 0))

    def test_a_long_session_clears_the_failure_counter(self) -> None:
        action, failures = next_low_latency_action(1, 92, 120.0)
        self.assertEqual((action, failures), (None, 0))

    def test_recommended_latency_is_never_restored(self) -> None:
        action, failures = next_low_latency_action(1, DEFAULT_LATENCY_MS, 1.0)
        self.assertEqual((action, failures), (None, 0))


if __name__ == "__main__":
    unittest.main()
