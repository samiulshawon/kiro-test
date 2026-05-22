"""yt-dlp wrapper.

Responsibilities:
  * Detect direct file links (no extraction needed).
  * Otherwise call yt-dlp to enumerate available formats / qualities.
  * Return a normalized payload the frontend can render.
"""
from __future__ import annotations

import asyncio
import os
import re
from typing import Any
from urllib.parse import urlparse, unquote

import yt_dlp


# Extensions that imply the URL is already a direct media file.
_DIRECT_EXT = {
    "mp4", "m4v", "mkv", "webm", "avi", "mov", "flv", "wmv", "ts",
    "mp3", "m4a", "aac", "ogg", "opus", "wav", "flac",
}

# Patterns we always treat as needing yt-dlp (HLS / DASH manifests).
_MANIFEST_RE = re.compile(r"\.(m3u8|mpd)(\?|$)", re.IGNORECASE)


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


def _normalize_format(f: dict[str, Any]) -> dict[str, Any] | None:
    """Pick the bits the UI actually needs from a yt-dlp format dict."""
    url = f.get("url")
    if not url:
        return None

    # Skip storyboard / image-only "formats".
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

    # Build human label.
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
        "url": url,
        "http_headers": f.get("http_headers") or {},
    }


def _rank(fmt: dict[str, Any]) -> tuple:
    """Sort key: prefer combined a+v, then height, then bitrate."""
    has_v = fmt["vcodec"] not in (None, "none")
    has_a = fmt["acodec"] not in (None, "none")
    combined = 1 if (has_v and has_a) else 0
    height = fmt.get("height") or 0
    tbr = fmt.get("tbr") or fmt.get("abr") or 0
    return (combined, height, tbr)


def _extract_sync(url: str) -> dict[str, Any]:
    """Blocking yt-dlp call. Run in a thread."""
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "nocheckcertificate": True,
        "extract_flat": False,
        # Keep things responsive — don't waste time on unrelated things.
        "noplaylist": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)

    # Playlist? Take the first entry.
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

    title = info.get("title") or "video"
    # Sanitize title for filename use.
    safe_title = re.sub(r'[\\/*?:"<>|\r\n]+', "_", title).strip() or "video"

    return {
        "title": title,
        "filename_base": safe_title,
        "thumbnail": info.get("thumbnail"),
        "duration": info.get("duration"),
        "uploader": info.get("uploader"),
        "webpage_url": info.get("webpage_url") or url,
        "formats": formats,
    }


async def extract(url: str) -> dict[str, Any]:
    """Async wrapper. Either marks URL as direct or returns yt-dlp formats."""
    url = url.strip()
    if not url:
        raise ValueError("Empty URL.")
    if not (url.startswith("http://") or url.startswith("https://")):
        raise ValueError("Only http(s) URLs are supported.")

    if is_direct_media_link(url):
        path = urlparse(url).path
        base = os.path.basename(unquote(path)) or "video"
        ext = _ext_from_url(url) or "mp4"
        name = base.rsplit(".", 1)[0] if "." in base else base
        return {
            "kind": "direct",
            "title": name,
            "filename_base": name,
            "ext": ext,
            "webpage_url": url,
            "formats": [],
        }

    info = await asyncio.to_thread(_extract_sync, url)
    info["kind"] = "extracted"
    return info
