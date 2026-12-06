from __future__ import annotations

import unittest

from pyatv import const

from airrelay.devices import dedupe_discovered, device_identity


class FakeService:
    def __init__(self, protocol, enabled=True) -> None:
        self.protocol = protocol
        self.enabled = enabled


class FakeInfo:
    def __init__(self, mac: str | None) -> None:
        self.mac = mac


class FakeConfig:
    def __init__(self, identifier, address, name, mac, services) -> None:
        self.identifier = identifier
        self.address = address
        self.name = name
        self.device_info = FakeInfo(mac)
        self.services = services

    def get_service(self, protocol):
        return next((service for service in self.services if service.protocol == protocol), None)


class DeviceTests(unittest.TestCase):
    def test_deduplicates_same_mac_and_prefers_richer_config(self) -> None:
        raop = FakeConfig(
            "old",
            "192.168.1.10",
            "HomePod",
            "AA:BB:CC:DD:EE:FF",
            [FakeService(const.Protocol.RAOP)],
        )
        richer = FakeConfig(
            "new",
            "192.168.1.10",
            "HomePod",
            "AA:BB:CC:DD:EE:FF",
            [
                FakeService(const.Protocol.RAOP),
                FakeService(const.Protocol.AirPlay),
            ],
        )

        found = dedupe_discovered([raop, richer])
        self.assertEqual(found, [richer])
        self.assertEqual(device_identity(raop), device_identity(richer))

    def test_keeps_distinct_devices(self) -> None:
        first = FakeConfig(
            "one",
            "192.168.1.10",
            "One",
            "AA:BB:CC:DD:EE:01",
            [FakeService(const.Protocol.RAOP)],
        )
        second = FakeConfig(
            "two",
            "192.168.1.11",
            "Two",
            "AA:BB:CC:DD:EE:02",
            [FakeService(const.Protocol.RAOP)],
        )

        self.assertEqual(len(dedupe_discovered([first, second])), 2)
        self.assertNotEqual(device_identity(first), device_identity(second))


if __name__ == "__main__":
    unittest.main()
