"""yt-dlp wrapper + host-extractor dispatcher.

Resolution order for any incoming URL:

  1. If a registered file host matches (Rapidgator / Keep2Share / 1fichier),
     route through that host's official premium API. Returns `kind="hosted"`
     or `kind="credentials_required"` if creds were missing.
  2. If the URL looks like a direct media file (.mp4, .mkv, ...), return
     `kind="direct"` and skip extraction entirely.
  3. Otherwise hand the URL to yt-dlp. Returns `kind="extracted"` with one
     entry per format / quality.

Each downloadable thing carries an internal `_resolved` dict containing the
final URL + headers + referer the downloader will use. main.py converts
those into opaque tickets so the browser never sees them.
"""
from __future__ import annotations

import asyncio
import os
import re
from typing import Any
from urllib.parse import urlparse, unquote

import yt_dlp

from .hosts import (
    CredentialsRequiredError,
    HostError,
    find_host,
)


# Extensions that imply the URL is already a direct media file.
_DIRECT_EXT = {
    "mp4", "m4v", "mkv", "webm", "avi", "mov", "flv", "wmv", "ts",
    "mp3", "m4a", "aac", "ogg", "opus", "wav", "flac",
}

# Patterns we always treat as needing yt-dlp (HLS / DASH manifests).
_MANIFEST_RE = re.compile(r"\.(m3u8|mpd)(\?|$)", re.IGNORECASE)


# --------------------------- Generic helpers ----------------------------- #


def _ext_from_url(url: str) -> str | None:
    path = urlparse(url).path
    base = os.path.basename(unquote(path))
    if "." not in base:
        return None
    return base.rsplit(".", 1)[-1].lower()


def is_direct_media_link(url: str) -> bool:
    """Heuristic — true means we can skip yt-dlp and stream directly."""
    if _MANIFEST_RE.search(url):
        return False
    ext = _ext_from_url(url)
    return ext in _DIRECT_EXT if ext else False


def _safe(name: str) -> str:
    return re.sub(r'[\\/*?:"<>|\r\n]+', "_", name).strip() or "video"


# ----------------------- yt-dlp format normalization -------------------- #


def _normalize_format(f: dict[str, Any]) -> dict[str, Any] | None:
    url = f.get("url")
    if not url:
        return None

    vcodec = f.get("vcodec")
    acodec = f.get("acodec")
    if vcodec == "none" and acodec == "none":
        return None

    height = f.get("height")
    fps = f.get("fps")
    abr = f.get("abr")
    tbr = f.get("tbr")
    ext = f.get("ext") or "mp4"
    filesize = f.get("filesize") or f.get("filesize_approx")

    if vcodec and vcodec != "none":
        label = f"{height}p" if height else (f.get("format_note") or "video")
        if fps and fps > 30:
            label += f"{int(fps)}"
        if acodec == "none":
            label += " (video only)"
        else:
            label += " + audio"
    else:
        label = f"audio {int(abr)}kbps" if abr else "audio"

    proto = f.get("protocol") or ""
    is_manifest = "m3u8" in proto or "dash" in proto or "http_dash" in proto

    return {
        "format_id": f.get("format_id"),
        "label": label,
        "ext": ext,
        "height": height,
        "fps": fps,
        "abr": abr,
        "tbr": tbr,
        "filesize": filesize,
        "vcodec": vcodec,
        "acodec": acodec,
        "protocol": proto,
        "is_manifest": is_manifest,
        # Internal — main.py converts this into an opaque ticket before
        # the response is sent to the browser.
        "_resolved": {
            "url": url,
            "headers": dict(f.get("http_headers") or {}),
            "referer": None,  # filled in by extract()
        },
    }


def _rank(fmt: dict[str, Any]) -> tuple:
    has_v = fmt["vcodec"] not in (None, "none")
    has_a = fmt["acodec"] not in (None, "none")
    combined = 1 if (has_v and has_a) else 0
    height = fmt.get("height") or 0
    tbr = fmt.get("tbr") or fmt.get("abr") or 0
    return (combined, height, tbr)


def _extract_ytdlp_sync(url: str) -> dict[str, Any]:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "nocheckcertificate": True,
        "extract_flat": False,
        "noplaylist": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)

    if info.get("_type") == "playlist":
        entries = info.get("entries") or []
        if not entries:
            raise RuntimeError("Playlist contains no playable entries.")
        info = entries[0]

    raw_formats = info.get("formats") or []
    if not raw_formats and info.get("url"):
        raw_formats = [info]

    formats: list[dict[str, Any]] = []
    for f in raw_formats:
        n = _normalize_format(f)
        if n:
            formats.append(n)

    if not formats:
        raise RuntimeError("No downloadable formats were found for this URL.")

    formats.sort(key=_rank, reverse=True)

    # Stamp Referer onto every format's _resolved so the downloader sends it.
    referer = info.get("webpage_url") or url
    for fmt in formats:
        fmt["_resolved"]["referer"] = referer

    title = info.get("title") or "video"
    return {
        "title": title,
        "filename_base": _safe(title),
        "thumbnail": info.get("thumbnail"),
        "duration": info.get("duration"),
        "uploader": info.get("uploader"),
        "webpage_url": referer,
        "formats": formats,
    }


# ----------------------------- Public API ------------------------------- #


async def extract(
    url: str, credentials_by_host: dict[str, dict[str, str]] | None = None
) -> dict[str, Any]:
    """Resolve `url` into something the downloader can fetch.

    `credentials_by_host` is a case-insensitive mapping keyed by host NAME
    (e.g. {"Rapidgator": {"login":"...","password":"..."}}).
    """
    url = url.strip()
    if not url:
        raise ValueError("Empty URL.")
    if not (url.startswith("http://") or url.startswith("https://")):
        raise ValueError("Only http(s) URLs are supported.")

    # 1. File-host first.
    host = find_host(url)
    if host is not None:
        creds = _lookup_creds(credentials_by_host, host.NAME)
        try:
            resolved = await host.resolve(url, creds)
        except CredentialsRequiredError as e:
            return {
                "kind": "credentials_required",
                "host": e.host_name,
                "fields": [f.to_dict() for f in e.fields],
                "hint": e.hint,
                "webpage_url": url,
            }
        except HostError as e:
            raise RuntimeError(str(e))

        name_base = resolved.filename
        if "." in name_base:
            name_base = name_base.rsplit(".", 1)[0]
        return {
            "kind": "hosted",
            "host": host.NAME,
            "title": resolved.filename,
            "filename_base": _safe(name_base),
            "ext": resolved.ext or "bin",
            "size": resolved.size,
            "webpage_url": url,
            "formats": [],  # single direct file, no quality choice
            "_resolved": {
                "url": resolved.url,
                "headers": dict(resolved.headers or {}),
                "referer": resolved.referer,
            },
        }

    # 2. Direct media link.
    if is_direct_media_link(url):
        path = urlparse(url).path
        base = os.path.basename(unquote(path)) or "video"
        ext = _ext_from_url(url) or "mp4"
        name = base.rsplit(".", 1)[0] if "." in base else base
        return {
            "kind": "direct",
            "title": name,
            "filename_base": _safe(name),
            "ext": ext,
            "webpage_url": url,
            "formats": [],
            "_resolved": {"url": url, "headers": {}, "referer": None},
        }

    # 3. yt-dlp.
    info = await asyncio.to_thread(_extract_ytdlp_sync, url)
    info["kind"] = "extracted"
    return info


def _lookup_creds(
    creds_by_host: dict[str, dict[str, str]] | None, host_name: str
) -> dict[str, str] | None:
    if not creds_by_host:
        return None
    # Case-insensitive lookup — frontend may use lowercased keys.
    target = host_name.casefold()
    for k, v in creds_by_host.items():
        if isinstance(k, str) and k.casefold() == target and isinstance(v, dict):
            return {str(kk): str(vv) for kk, vv in v.items() if vv is not None}
    return None
