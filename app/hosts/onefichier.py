"""1fichier host extractor.

Uses the official 1fichier API:

    POST https://api.1fichier.com/v1/download/get_token.cgi
        Headers: Authorization: Bearer <API_KEY>
                 Content-Type: application/json
        Body:    { "url": "https://1fichier.com/?xxxxxxxxxxxx" }
        →        { "status": "OK", "url": "https://..." }

The API key comes from the user's premium account
(Account → Parameters → API Key). No login flow needed.

The returned URL is a signed, range-capable direct link served by 1fichier's
edge — the parallel downloader will fully utilize it.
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


_API = "https://api.1fichier.com/v1"

# 1fichier file IDs look like 5-20 lowercase alnum; they appear after `?`
# in the canonical URL: https://1fichier.com/?abc123def
_ID_QS_RE = re.compile(r"^[a-z0-9]{4,32}$", re.IGNORECASE)


class OneFichierHost(HostBase):
    NAME = "1fichier"
    DOMAINS = ("1fichier.com", "alterupload.com", "desfichiers.com",
               "megadl.fr", "mesfichiers.org", "piecejointe.net",
               "pjointe.com", "tenvoi.com", "dl4free.com")
    HINT = (
        "A 1fichier *premium* API key is required (Account → Parameters → "
        "API Key). The API returns a direct, range-capable URL that the "
        "parallel downloader can saturate."
    )
    CREDS = (
        CredField(
            "api_key", "API key", "password", "abc123…",
            help="Found in your 1fichier account under Parameters → API Key.",
        ),
    )

    async def resolve(
        self, url: str, creds: dict[str, str] | None
    ) -> ResolvedFile:
        creds = dict(creds or {})
        creds.setdefault("api_key", os.environ.get("ONEFICHIER_API_KEY", ""))

        if not creds.get("api_key"):
            raise CredentialsRequiredError(self.NAME, list(self.CREDS), self.HINT)

        # Normalize the URL — 1fichier accepts the full link in the JSON body.
        url = self._canonical_url(url)

        headers = {
            "Authorization": f"Bearer {creds['api_key']}",
            "Content-Type": "application/json",
        }
        # `inline=0` ensures attachment (download) headers; `cdn=1` lets the
        # API choose the fastest CDN node.
        body = {"url": url, "inline": 0, "cdn": 1}
        resp = await api_request(
            "POST", f"{_API}/download/get_token.cgi",
            json_body=body, headers=headers,
        )

        if resp.get("status") != "OK":
            msg = resp.get("message") or resp.get("_text") or resp
            raise HostError(f"1fichier API rejected the request: {msg}")
        direct = resp.get("url")
        if not direct:
            raise HostError("1fichier did not return a download URL.")

        filename = self._fallback_name(url)
        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else None
        return ResolvedFile(
            url=direct,
            filename=filename,
            ext=ext,
            referer="https://1fichier.com/",
        )

    # ---------- helpers ----------

    @staticmethod
    def _canonical_url(url: str) -> str:
        """1fichier URLs come in many flavors; the API accepts the original.

        We just sanity-check it has a recognizable file id.
        """
        try:
            p = urlparse(url)
            qs = p.query.strip("&= ")
            if qs and _ID_QS_RE.match(qs):
                return f"https://1fichier.com/?{qs}"
            # /?id format already handled above; otherwise return as-is.
        except Exception:
            pass
        return url

    @staticmethod
    def _fallback_name(url: str) -> str:
        try:
            p = urlparse(url)
            qs = p.query.strip("&= ")
            if qs:
                return f"1fichier-{qs}"
        except Exception:
            pass
        return "1fichier-file"
