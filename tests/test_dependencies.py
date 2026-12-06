from __future__ import annotations

import inspect
import unittest

from srptools import SRPClientSession


class DependencyTests(unittest.TestCase):
    def test_srptools_accepts_a_positional_private_value(self) -> None:
        """pyatv 0.18.0 pairs with SRPClientSession(context, private).

        srptools 2.0.0 changed that parameter to keyword-only, which fails the
        AirPlay handshake with a TypeError deep inside pyatv and leaves the app
        silent with no obvious cause. requirements.txt pins 1.0.1; this test
        fails if the pin is dropped or a floating resolver upgrades it.
        """
        parameters = list(
            inspect.signature(SRPClientSession.__init__).parameters.values()
        )
        positional = [
            parameter
            for parameter in parameters
            if parameter.kind
            in (parameter.POSITIONAL_ONLY, parameter.POSITIONAL_OR_KEYWORD)
        ]
        self.assertGreaterEqual(
            len(positional), 3, "SRPClientSession must take (context, private)"
        )


if __name__ == "__main__":
    unittest.main()
