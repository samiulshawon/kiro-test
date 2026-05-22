"""Rapidgator host extractor.

Uses the official Rapidgator API v2:

    1) GET /api/v2/user/login?login=EMAIL&password=PASS&twofa=CODE
       → { "response": { "token": "..." }, "status": 200 }

    2) GET /api/v2/file/info?token=TOKEN&url=URL
       → { "response": { "filename": "...", "size": N, ... }, "status": 200 }

    3) GET /api/v2/file/download?token=TOKEN&url=URL
       → { "response": { "download_url": "https://pr/..." }, "status": 200 }

The returned `download_url` is a signed, range-capable URL on the Rapidgator
edge — exactly what we want to feed to the parallel chunked downloader.

Note on speed: free Rapidgator accounts have intentional bandwidth caps that
no client-side trick can lift. With *premium* credentials the API hands back
URLs that allow multiple concurrent connections and saturate your line —
that is precisely the path this extractor takes.
"""
from __future__ import annotations

import os
from urllib.parse import urlparse

from .base import (
    CredField,
    CredentialsRequiredError,
    HostBase,
    HostError,
    ResolvedFile,
    api_request,
)


_API = "https://rapidgator.net/api/v2"


class RapidgatorHost(HostBase):
    NAME = "Rapidgator"
    DOMAINS = ("rapidgator.net", "rg.to")
    HINT = (
        "Premium Rapidgator credentials are required. The API returns a "
        "direct, range-capable URL that the parallel downloader can fully "
        "saturate."
    )
    CREDS = (
        CredField("login", "Email / login", "text", "you@example.com"),
        CredField("password", "Password", "password"),
        CredField(
            "twofa", "2FA code (optional)", "text", "",
            help="Only if 2FA is enabled on your account.",
        ),
    )

    async def resolve(
        self, url: str, creds: dict[str, str] | None
    ) -> ResolvedFile:
        # Allow env-var override so server operators can configure once.
        creds = dict(creds or {})
        creds.setdefault("login", os.environ.get("RAPIDGATOR_LOGIN", ""))
        creds.setdefault("password", os.environ.get("RAPIDGATOR_PASSWORD", ""))

        if not (creds.get("login") and creds.get("password")):
            raise CredentialsRequiredError(self.NAME, list(self.CREDS), self.HINT)

        # 1. Login → token.
        params = {"login": creds["login"], "password": creds["password"]}
        if creds.get("twofa"):
            params["twofa"] = creds["twofa"]
        login = await api_request("GET", f"{_API}/user/login", params=params)
        token = (login.get("response") or {}).get("token")
        if not token:
            details = login.get("details") or login.get("response") or login
            raise HostError(f"Rapidgator login failed: {details}")

        # 2. File info → filename + size (best-effort, helpful for UI).
        filename = self._fallback_name(url)
        size: int | None = None
        try:
            info = await api_request(
                "GET", f"{_API}/file/info",
                params={"token": token, "url": url},
            )
            r = (info.get("response") or {})
            filename = r.get("filename") or filename
            if isinstance(r.get("size"), (int, float)):
                size = int(r["size"])
        except Exception:
            pass  # info is best-effort; continue to download URL

        # 3. Resolve the download URL.
        dl = await api_request(
            "GET", f"{_API}/file/download",
            params={"token": token, "url": url},
        )
        if (dl.get("status") or 0) != 200:
            details = dl.get("details") or dl.get("response") or dl
            raise HostError(f"Rapidgator download URL request failed: {details}")
        direct = (dl.get("response") or {}).get("download_url")
        if not direct:
            raise HostError("Rapidgator did not return a download URL.")

        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else None
        return ResolvedFile(
            url=direct,
            filename=filename,
            size=size,
            ext=ext,
            referer="https://rapidgator.net/",
        )

    @staticmethod
    def _fallback_name(url: str) -> str:
        """Best-effort filename guess from URL path."""
        try:
            parts = [p for p in urlparse(url).path.split("/") if p]
            # Typical: /file/<id>/<filename.ext>
            if len(parts) >= 3 and parts[0] == "file":
                return parts[-1]
            return parts[-1] if parts else "rapidgator-file"
        except Exception:
            return "rapidgator-file"
