"""Shared host-extractor primitives."""
from __future__ import annotations

import ssl
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import aiohttp
import certifi


# --------------------------- Public types --------------------------------- #


@dataclass
class CredField:
    """Describes one credential field a host needs from the user."""

    key: str
    label: str
    type: str = "text"  # "text" | "password"
    placeholder: str = ""
    help: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "key": self.key,
            "label": self.label,
            "type": self.type,
            "placeholder": self.placeholder,
            "help": self.help,
        }


@dataclass
class ResolvedFile:
    """What a host extractor returns once a direct URL is obtained."""

    url: str  # direct download URL (range-capable, signed/temporary)
    filename: str
    size: int | None = None
    ext: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    referer: str | None = None  # passed to the downloader for hotlink-protected CDNs


class HostError(RuntimeError):
    """Generic host-side problem (auth failed, file not found, quota, etc.)."""


class CredentialsRequiredError(Exception):
    """Raised when a host needs credentials the request didn't include.

    Carries the list of fields the UI should render so the user can supply
    them.
    """

    def __init__(self, host_name: str, fields: list[CredField], hint: str = ""):
        self.host_name = host_name
        self.fields = fields
        self.hint = hint
        super().__init__(f"{host_name} requires credentials")


# ------------------------------ Base class -------------------------------- #


class HostBase:
    """Subclass me for each new file host."""

    NAME: str = ""  # human-readable, e.g. "Rapidgator"
    DOMAINS: tuple[str, ...] = ()  # substrings of host that identify this host
    CREDS: tuple[CredField, ...] = ()  # required credential fields
    HINT: str = ""  # shown next to the credential form in the UI

    # ---- URL matching ----

    def matches(self, url: str) -> bool:
        try:
            host = (urlparse(url).hostname or "").lower()
        except Exception:
            return False
        return any(d in host for d in self.DOMAINS)

    def cred_fields(self) -> list[dict[str, str]]:
        return [c.to_dict() for c in self.CREDS]

    # ---- subclasses implement this ----

    async def resolve(
        self, url: str, creds: dict[str, str] | None
    ) -> ResolvedFile:
        raise NotImplementedError

    # ---- helpers ----

    def _need_creds(self, creds: dict[str, str] | None) -> dict[str, str]:
        creds = {k: v for k, v in (creds or {}).items() if v}
        missing = [c for c in self.CREDS if c.key not in creds]
        if missing:
            raise CredentialsRequiredError(self.NAME, list(self.CREDS), self.HINT)
        return creds


# ---------------------------- Shared HTTP --------------------------------- #


_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=certifi.where())


async def api_request(
    method: str,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: Any | None = None,
    data: Any | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 25.0,
) -> dict[str, Any]:
    """One-shot JSON-ish HTTP request used by host extractors.

    Returns the parsed JSON. If the body isn't JSON, returns
    `{"_status": status, "_text": body}` so callers can still inspect.
    """
    h = {"User-Agent": _BROWSER_UA, "Accept": "application/json, */*"}
    if headers:
        h.update(headers)

    connector = aiohttp.TCPConnector(ssl=_ssl_context())
    async with aiohttp.ClientSession(
        connector=connector,
        timeout=aiohttp.ClientTimeout(total=timeout),
    ) as session:
        async with session.request(
            method, url, params=params, json=json_body, data=data, headers=h
        ) as r:
            text = await r.text()
            ct = r.headers.get("Content-Type", "")
            if "json" in ct or text.lstrip().startswith(("{", "[")):
                try:
                    parsed = await _parse_json(r, text)
                    if isinstance(parsed, dict):
                        parsed.setdefault("_status", r.status)
                    return parsed if isinstance(parsed, dict) else {
                        "_status": r.status, "data": parsed,
                    }
                except Exception:
                    pass
            return {"_status": r.status, "_text": text[:1000]}


async def _parse_json(resp: aiohttp.ClientResponse, text: str) -> Any:
    # aiohttp's .json() refuses some content-types; parse the text we already have.
    import json
    return json.loads(text)
