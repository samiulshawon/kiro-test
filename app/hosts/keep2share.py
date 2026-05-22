"""Keep2Share (k2s.cc) host extractor.

Uses the official Keep2Share API v2:

    POST https://keep2share.cc/api/v2/login
        body: { "username": "...", "password": "..." }
        →    { "status": "success", "auth_token": "..." }

    POST https://keep2share.cc/api/v2/getUrl
        body: { "auth_token": "...", "file_id": "...", "free_download_key": null }
        →    { "status": "success", "url": "https://..." }

    POST https://keep2share.cc/api/v2/getFilesInfo  (optional, for filename/size)
        body: { "auth_token": "...", "ids": ["..."] }

The returned `url` is range-capable on premium accounts; our parallel
chunked downloader will use the full bandwidth Keep2Share grants.
"""
from __future__ import annotations

import os
import re
from urllib.parse import urlparse

from .base import (
    CredField,
    CredentialsRequiredError,
    HostBase,
    HostError,
    ResolvedFile,
    api_request,
)


_API = "https://keep2share.cc/api/v2"

# /file/<id> or /file/<id>/<name>; id is alnum, often 12-16 chars.
_FILE_ID_RE = re.compile(r"/file/([A-Za-z0-9]+)", re.IGNORECASE)


class Keep2ShareHost(HostBase):
    NAME = "Keep2Share"
    DOMAINS = ("keep2share.cc", "k2s.cc", "keep2share.com")
    HINT = (
        "Premium Keep2Share credentials are required. With premium the API "
        "returns a direct URL that supports range requests — the parallel "
        "downloader will use every available connection."
    )
    CREDS = (
        CredField("username", "Email / username", "text"),
        CredField("password", "Password", "password"),
    )

    async def resolve(
        self, url: str, creds: dict[str, str] | None
    ) -> ResolvedFile:
        creds = dict(creds or {})
        creds.setdefault("username", os.environ.get("K2S_USERNAME", ""))
        creds.setdefault("password", os.environ.get("K2S_PASSWORD", ""))

        if not (creds.get("username") and creds.get("password")):
            raise CredentialsRequiredError(self.NAME, list(self.CREDS), self.HINT)

        file_id = self._extract_file_id(url)
        if not file_id:
            raise HostError("Could not parse the Keep2Share file ID from the URL.")

        # 1. Login.
        login = await api_request(
            "POST", f"{_API}/login",
            json_body={"username": creds["username"], "password": creds["password"]},
        )
        if login.get("status") != "success" or not login.get("auth_token"):
            msg = login.get("message") or login.get("code") or login
            raise HostError(f"Keep2Share login failed: {msg}")
        token = login["auth_token"]

        # 2. File info (best-effort).
        filename = self._fallback_name(url, file_id)
        size: int | None = None
        try:
            info = await api_request(
                "POST", f"{_API}/getFilesInfo",
                json_body={"auth_token": token, "ids": [file_id]},
            )
            files = info.get("files") or []
            if files:
                first = files[0] or {}
                filename = first.get("name") or filename
                if isinstance(first.get("size"), (int, float)):
                    size = int(first["size"])
                # Block premium-only or unavailable files early.
                if first.get("is_available") is False:
                    raise HostError(
                        "This file is not currently available on Keep2Share."
                    )
        except HostError:
            raise
        except Exception:
            pass

        # 3. Get the direct URL.
        body = {"auth_token": token, "file_id": file_id, "free_download_key": None}
        dl = await api_request("POST", f"{_API}/getUrl", json_body=body)
        if dl.get("status") != "success":
            code = dl.get("code") or dl.get("message") or dl
            raise HostError(f"Keep2Share URL request failed: {code}")
        direct = dl.get("url")
        if not direct:
            raise HostError("Keep2Share did not return a download URL.")

        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else None
        return ResolvedFile(
            url=direct,
            filename=filename,
            size=size,
            ext=ext,
            referer="https://k2s.cc/",
        )

    # ---------- helpers ----------

    @staticmethod
    def _extract_file_id(url: str) -> str | None:
        m = _FILE_ID_RE.search(url)
        return m.group(1) if m else None

    @staticmethod
    def _fallback_name(url: str, file_id: str) -> str:
        try:
            parts = [p for p in urlparse(url).path.split("/") if p]
            if len(parts) >= 3:
                return parts[-1]
        except Exception:
            pass
        return f"k2s-{file_id}"
