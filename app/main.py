"""FastAPI entrypoint.

Routes
------
GET  /                    → serves the SPA (static/index.html)
POST /api/extract         → { url } → format list / direct-link marker
GET  /api/download        → streams the chosen format with parallel chunking
GET  /api/health          → liveness probe
"""
from __future__ import annotations

import logging
import os
import re
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import extractor as extractor_mod
from .downloader import DEFAULT_CONNECTIONS, MAX_CONNECTIONS, stream_download

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s | %(message)s",
)
log = logging.getLogger("app")

app = FastAPI(title="Turbo Video Downloader", version="1.0.0")

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")


# ----------------------------- Models -------------------------------------- #


class ExtractRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=4096)


# ----------------------------- Helpers ------------------------------------- #


_FILENAME_SAFE_RE = re.compile(r'[\\/*?:"<>|\r\n\t]+')


def _safe_filename(name: str, ext: str | None) -> str:
    name = _FILENAME_SAFE_RE.sub("_", name).strip().strip(".")
    if not name:
        name = "video"
    if ext and not name.lower().endswith("." + ext.lower()):
        name = f"{name}.{ext}"
    # Cap length — some filesystems hate >255 byte names.
    if len(name.encode("utf-8")) > 200:
        stem, _, e = name.rpartition(".")
        name = (stem[:180] + "." + e) if e else stem[:200]
    return name


def _content_disposition(filename: str) -> str:
    """RFC 5987 encoded Content-Disposition that handles unicode filenames."""
    # ASCII fallback for ancient clients.
    ascii_fallback = filename.encode("ascii", "ignore").decode("ascii") or "video"
    quoted = quote(filename, safe="")
    return (
        f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{quoted}'
    )


def _find_format(formats: list[dict[str, Any]], format_id: str | None):
    if not formats:
        return None
    if format_id:
        for f in formats:
            if str(f.get("format_id")) == str(format_id):
                return f
    # Fall back to the highest-ranked format (already sorted by extractor).
    return formats[0]


# ------------------------------ Routes ------------------------------------- #


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/extract")
async def api_extract(req: ExtractRequest) -> JSONResponse:
    try:
        info = await extractor_mod.extract(req.url)
        return JSONResponse(info)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:  # noqa: BLE001
        log.exception("extract failed")
        msg = str(e) or "Failed to extract video info."
        # Heuristic mapping for common user-facing problems.
        low = msg.lower()
        if "geo" in low or "country" in low:
            hint = "This video appears to be geo-blocked at the source."
        elif "private" in low or "members-only" in low:
            hint = "This video is private or members-only."
        elif "sign in" in low or "login" in low:
            hint = "The source requires a login that this app cannot perform."
        elif "unsupported url" in low:
            hint = "This URL isn't supported by the extractor."
        else:
            hint = "Could not parse this URL."
        raise HTTPException(status_code=422, detail=f"{hint} ({msg})")


@app.get("/api/download")
async def api_download(
    url: str = Query(..., min_length=1, max_length=4096),
    format_id: str | None = Query(None, max_length=128),
    filename: str | None = Query(None, max_length=255),
    connections: int = Query(DEFAULT_CONNECTIONS, ge=1, le=MAX_CONNECTIONS),
) -> StreamingResponse:
    # 1. Resolve the actual media URL + headers.
    try:
        info = await extractor_mod.extract(url)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:  # noqa: BLE001
        log.exception("extract during download failed")
        raise HTTPException(status_code=422, detail=f"Could not resolve URL: {e}")

    if info.get("kind") == "direct":
        media_url = info["webpage_url"]
        ext = info.get("ext") or "mp4"
        base = filename or info.get("filename_base") or "video"
        out_name = _safe_filename(base, ext)
        extra_headers: dict[str, str] = {}
        referer: str | None = None
    else:
        fmt = _find_format(info.get("formats") or [], format_id)
        if not fmt:
            raise HTTPException(status_code=404, detail="No matching format.")
        if fmt.get("is_manifest"):
            raise HTTPException(
                status_code=501,
                detail=(
                    "This format is an HLS/DASH manifest. Pick a non-manifest "
                    "quality (e.g. a progressive MP4) from the list."
                ),
            )
        media_url = fmt["url"]
        ext = fmt.get("ext") or "mp4"
        base = filename or info.get("filename_base") or "video"
        out_name = _safe_filename(base, ext)
        extra_headers = dict(fmt.get("http_headers") or {})
        referer = info.get("webpage_url") or url

    # 2. Kick off the parallel streaming download.
    try:
        gen, total_size, content_type = await stream_download(
            media_url,
            referer=referer,
            extra_headers=extra_headers,
            connections=connections,
        )
    except Exception as e:  # noqa: BLE001
        log.exception("stream_download init failed")
        raise HTTPException(status_code=502, detail=f"Origin error: {e}")

    headers = {
        "Content-Disposition": _content_disposition(out_name),
        "Cache-Control": "no-store",
        "X-Accel-Buffering": "no",  # disable proxy buffering if any
    }
    if total_size is not None:
        headers["Content-Length"] = str(total_size)

    media_type = content_type or "application/octet-stream"
    return StreamingResponse(gen, media_type=media_type, headers=headers)


# ----------------------------- Static SPA ---------------------------------- #


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


# Mount static AFTER explicit routes so `/api/...` always wins.
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
