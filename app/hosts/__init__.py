"""File-host extractors.

Each host module exposes a single class derived from `HostBase`. They turn a
host-specific URL (e.g. https://rapidgator.net/file/...) into a direct,
range-capable download URL by calling that host's *official premium API*
with credentials supplied by the user.

Once the direct URL is obtained, it is fed to the existing parallel chunked
downloader, so the high-speed download feature is fully preserved.
"""
from __future__ import annotations

from .base import (
    CredentialsRequiredError,
    HostBase,
    HostError,
    ResolvedFile,
)
from .keep2share import Keep2ShareHost
from .onefichier import OneFichierHost
from .rapidgator import RapidgatorHost

# Order matters only for tie-breaking; URLs match exactly one host in practice.
HOSTS: list[HostBase] = [
    RapidgatorHost(),
    Keep2ShareHost(),
    OneFichierHost(),
]


def find_host(url: str) -> HostBase | None:
    for h in HOSTS:
        if h.matches(url):
            return h
    return None


__all__ = [
    "HOSTS",
    "HostBase",
    "HostError",
    "CredentialsRequiredError",
    "ResolvedFile",
    "find_host",
]
