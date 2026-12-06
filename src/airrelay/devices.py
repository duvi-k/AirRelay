"""Discovery helpers for stable AirPlay device identity and deduplication."""

from __future__ import annotations

from collections.abc import Iterable

from pyatv import const


def _clean_mac(value: object) -> str:
    return str(value or "").replace(":", "").replace("-", "").strip().upper()


def device_identity(conf) -> str:
    """Return a key shared by mDNS and manual-IP discoveries of one receiver."""
    info = getattr(conf, "device_info", None)
    mac = _clean_mac(getattr(info, "mac", None))
    if mac:
        return f"mac:{mac}"
    identifier = getattr(conf, "identifier", None)
    if identifier:
        return f"id:{identifier}"
    return f"addr:{getattr(conf, 'address', '')}"


def _service_score(conf) -> int:
    score = 0
    if conf.get_service(const.Protocol.RAOP):
        score += 20
    if conf.get_service(const.Protocol.AirPlay):
        score += 10
    services = getattr(conf, "services", None) or ()
    score += sum(1 for service in services if getattr(service, "enabled", False))
    return score


def dedupe_discovered(configs: Iterable) -> list:
    """Collapse duplicate mDNS/manual results, keeping the richest config."""
    found: dict[str, object] = {}
    for conf in configs:
        key = device_identity(conf)
        current = found.get(key)
        if current is None or _service_score(conf) > _service_score(current):
            found[key] = conf
    return list(found.values())
