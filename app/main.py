"""FastAPI entrypoint.

Routes
------
GET  /                    → serves the SPA (static/index.html)
POST /api/extract         → { url, credentials? } → resolved info + tickets
GET  /api/download        → ticket=...  →  streams the file with parallel chunking
GET  /api/health          → liveness probe

Tickets
-------
`/api/extract` resolves a URL into one or more "downloadable formats" — each
gets an opaque ticket. The browser only ever sees the ticket; the actual
direct URL, request headers and referer live server-side. This means
credentials a user supplied to extract a Rapidgator/k2s/1fichier URL never
travel through the download endpoint.

Tickets expire after `TICKET_TTL_SECONDS`. Expired entries are pruned
lazily on every issue.
"""
from __future__ import annotations

import logging
import os
import re
import secrets
import time
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import extractor as extractor_mod
from .downloader import DEFAULT_CONNECTIONS, MAX_CONNECTIONS, stream_download
from .hosts import HOSTS

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s | %(message)s",
)
log = logging.getLogger("app")

app = FastAPI(title="Turbo Video Downloader", version="1.1.0")

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")


# ----------------------------- Tickets ------------------------------------ #

TICKET_TTL_SECONDS = 60 * 60  # 1 hour
_TICKETS: dict[str, dict[str, Any]] = {}


def _prune_tickets() -> None:
    now = time.time()
    expired = [k for k, v in _TICKETS.items() if v["expires"] < now]
    for k in expired:
        _TICKETS.pop(k, None)


def _issue_ticket(resolved: dict[str, Any]) -> str:
    """resolved = {url, headers, referer}"""
    _prune_tickets()
    tid = secrets.token_urlsafe(18)
    _TICKETS[tid] = {
        "url": resolved.get("url"),
        "headers": dict(resolved.get("headers") or {}),
        "referer": resolved.get("referer"),
        "expires": time.time() + TICKET_TTL_SECONDS,
    }
    return tid


def _redeem_ticket(tid: str) -> dict[str, Any] | None:
    t = _TICKETS.get(tid)
    if not t:
        return None
    if t["expires"] < time.time():
        _TICKETS.pop(tid, None)
        return None
    return t


# ----------------------------- Models ------------------------------------- #


class ExtractRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=4096)
    # Map: host NAME (case-insensitive) -> { field_key: value, ... }
    credentials: dict[str, dict[str, str]] | None = None


# ----------------------------- Helpers ------------------------------------ #


_FILENAME_SAFE_RE = re.compile(r'[\\/*?:"<>|\r\n\t]+')


def _safe_filename(name: str, ext: str | None) -> str:
    name = _FILENAME_SAFE_RE.sub("_", name).strip().strip(".")
    if not name:
        name = "video"
    if ext and not name.lower().endswith("." + ext.lower()):
        name = f"{name}.{ext}"
    if len(name.encode("utf-8")) > 200:
        stem, _, e = name.rpartition(".")
        name = (stem[:180] + "." + e) if e else stem[:200]
    return name


def _content_disposition(filename: str) -> str:
    ascii_fallback = filename.encode("ascii", "ignore").decode("ascii") or "video"
    quoted = quote(filename, safe="")
    return (
        f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{quoted}'
    )


def _attach_ticket(item: dict[str, Any]) -> None:
    """Replace `_resolved` with a public-safe `ticket` id, in place."""
    resolved = item.pop("_resolved", None)
    if resolved and resolved.get("url"):
        item["ticket"] = _issue_ticket(resolved)


def _public_extract_payload(info: dict[str, Any]) -> dict[str, Any]:
    """Strip server-only `_resolved` fields and replace them with tickets."""
    info = dict(info)  # shallow copy
    if info.get("kind") in ("direct", "hosted"):
        _attach_ticket(info)
    elif info.get("kind") == "extracted":
        out_formats = []
        for fmt in info.get("formats") or []:
            f = dict(fmt)
            _attach_ticket(f)
            out_formats.append(f)
        info["formats"] = out_formats
    return info


# ------------------------------ Routes ------------------------------------ #


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "tickets": str(len(_TICKETS))}


@app.get("/api/hosts")
async def list_hosts() -> JSONResponse:
    """Tells the frontend which file hosts are supported and what creds they need."""
    return JSONResponse(
        [
            {
                "name": h.NAME,
                "domains": list(h.DOMAINS),
                "fields": h.cred_fields(),
                "hint": h.HINT,
            }
            for h in HOSTS
        ]
    )


@app.post("/api/extract")
async def api_extract(req: ExtractRequest) -> JSONResponse:
    try:
        info = await extractor_mod.extract(req.url, req.credentials)
        public = _public_extract_payload(info)
        return JSONResponse(public)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:  # noqa: BLE001
        log.exception("extract failed")
        msg = str(e) or "Failed to extract video info."
        low = msg.lower()
        if "geo" in low or "country" in low:
            hint = "This video appears to be geo-blocked at the source."
        elif "private" in low or "members-only" in low:
            hint = "This video is private or members-only."
        elif "sign in" in low or "login" in low:
            hint = "The source requires a login that this app cannot perform."
        elif "unsupported url" in low:
            hint = (
                "This URL isn't supported. Rapidgator/Keep2Share/1fichier "
                "links require premium credentials — the UI will prompt you."
            )
        else:
            hint = "Could not parse this URL."
        raise HTTPException(status_code=422, detail=f"{hint} ({msg})")


@app.get("/api/download")
async def api_download(
    ticket: str = Query(..., min_length=8, max_length=64),
    filename: str | None = Query(None, max_length=255),
    ext: str | None = Query(None, max_length=16),
    connections: int = Query(DEFAULT_CONNECTIONS, ge=1, le=MAX_CONNECTIONS),
) -> StreamingResponse:
    t = _redeem_ticket(ticket)
    if not t:
        raise HTTPException(
            status_code=410, detail="Download ticket expired — analyze the URL again."
        )

    media_url = t["url"]
    extra_headers = dict(t.get("headers") or {})
    referer = t.get("referer")

    out_name = _safe_filename(filename or "video", ext)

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
        "X-Accel-Buffering": "no",
    }
    if total_size is not None:
        headers["Content-Length"] = str(total_size)

    media_type = content_type or "application/octet-stream"
    return StreamingResponse(gen, media_type=media_type, headers=headers)


# ----------------------------- Static SPA --------------------------------- #


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


# Mount static AFTER explicit routes so `/api/...` always wins.
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
