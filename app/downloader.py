"""Parallel multi-connection chunked downloader.

Strategy
--------
1. HEAD probe → learn Content-Length and whether `Range` is supported.
2. If yes: split into ~CHUNK_SIZE byte ranges and run N workers in parallel.
   Chunks are emitted to the client *in order* so the browser sees a normal
   streaming response. A bounded look-ahead keeps memory usage capped at
   roughly `CONNECTIONS * CHUNK_SIZE`.
3. If no (or HEAD failed / origin returned 200 to a Range request): fall back
   to a single-stream pass-through, still using a fast TCP read buffer.

Per-chunk retries with exponential backoff handle flaky origins / transient
4xx-5xx without dropping the whole download.
"""
from __future__ import annotations

import asyncio
import logging
import ssl
from dataclasses import dataclass
from typing import AsyncIterator
from urllib.parse import urlparse

import aiohttp
import certifi

log = logging.getLogger("downloader")


# ------------------------------ Tunables ------------------------------------

# Number of parallel HTTP connections to the origin per download.
# 8 is a good default; many CDNs cap per-connection bandwidth so going wider
# helps a lot. We cap at 16 to be polite.
DEFAULT_CONNECTIONS = 8
MAX_CONNECTIONS = 16

# Per-chunk size. 4 MiB is large enough that request overhead is negligible
# but small enough that workers stay busy and slow chunks don't stall the
# emitter for too long.
CHUNK_SIZE = 4 * 1024 * 1024

# If the file is smaller than this, parallel download is overkill — just stream.
PARALLEL_THRESHOLD = 2 * 1024 * 1024

# Per-chunk retry policy.
CHUNK_MAX_RETRIES = 4
CHUNK_BACKOFF_BASE = 0.5  # seconds; doubles each retry

# Overall request timeouts.
CONNECT_TIMEOUT = 20
READ_TIMEOUT = 60  # per chunk read

# Default browser-ish UA. A few CDNs 403 generic clients.
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


# ------------------------------ Data --------------------------------------- #


@dataclass
class ProbeResult:
    total_size: int | None
    accepts_range: bool
    content_type: str | None
    final_url: str  # after redirects


# ---------------------------- HTTP helpers --------------------------------- #


def _build_headers(extra: dict | None, referer: str | None) -> dict:
    h = {
        "User-Agent": DEFAULT_UA,
        "Accept": "*/*",
        "Accept-Encoding": "identity",  # don't let origin gzip — wastes CPU on video
    }
    if referer:
        h["Referer"] = referer
        # Origin header sometimes required by hotlink-protected CDNs.
        try:
            p = urlparse(referer)
            if p.scheme and p.netloc:
                h["Origin"] = f"{p.scheme}://{p.netloc}"
        except Exception:
            pass
    if extra:
        h.update(extra)
    return h


async def probe(
    session: aiohttp.ClientSession, url: str, headers: dict
) -> ProbeResult:
    """HEAD first; if HEAD doesn't *definitively* answer Range support, do a
    ranged GET probe to verify. Many origins support Range on GET but omit
    the `Accept-Ranges` header from HEAD, so we cannot rely on HEAD alone.
    """
    head_total: int | None = None
    head_accepts: bool | None = None  # None = "unknown"
    head_ct: str | None = None
    final_url = url

    try:
        async with session.head(url, headers=headers, allow_redirects=True) as r:
            if r.status < 400:
                cl = r.headers.get("Content-Length")
                head_total = int(cl) if cl and cl.isdigit() else None
                ar = r.headers.get("Accept-Ranges", "").lower().strip()
                if ar == "bytes":
                    head_accepts = True
                elif ar in ("none",):
                    head_accepts = False
                # otherwise leave as None (header absent → unknown)
                head_ct = r.headers.get("Content-Type")
                final_url = str(r.url)
    except Exception as e:
        log.debug("HEAD failed (%s); will probe with ranged GET", e)

    # HEAD said yes and gave us a size — we're done.
    if head_accepts is True and head_total is not None:
        return ProbeResult(head_total, True, head_ct, final_url)

    # HEAD said no — trust it and skip the ranged probe.
    if head_accepts is False:
        return ProbeResult(head_total, False, head_ct, final_url)

    # Unknown or HEAD failed: do a 1-byte ranged GET. A 206 response is the
    # definitive proof that Range works; the Content-Range header gives us
    # the total size for free.
    h = dict(headers)
    h["Range"] = "bytes=0-0"
    async with session.get(url, headers=h, allow_redirects=True) as r:
        total: int | None = head_total
        accepts = False
        if r.status == 206:
            accepts = True
            cr = r.headers.get("Content-Range")  # "bytes 0-0/12345"
            if cr and "/" in cr:
                tail = cr.split("/")[-1].strip()
                if tail.isdigit():
                    total = int(tail)
        elif r.status == 200:
            cl = r.headers.get("Content-Length")
            if cl and cl.isdigit():
                total = int(cl)
        # Drain the tiny body so the connection can be reused.
        await r.read()
        return ProbeResult(
            total_size=total,
            accepts_range=accepts,
            content_type=r.headers.get("Content-Type") or head_ct,
            final_url=str(r.url),
        )


async def _fetch_range(
    session: aiohttp.ClientSession,
    url: str,
    headers: dict,
    start: int,
    end: int,
) -> bytes:
    """Fetch [start, end] inclusive with retry/backoff."""
    last_err: Exception | None = None
    for attempt in range(CHUNK_MAX_RETRIES + 1):
        try:
            h = dict(headers)
            h["Range"] = f"bytes={start}-{end}"
            timeout = aiohttp.ClientTimeout(
                connect=CONNECT_TIMEOUT, sock_read=READ_TIMEOUT, total=None
            )
            async with session.get(
                url, headers=h, timeout=timeout, allow_redirects=True
            ) as r:
                if r.status in (200, 206):
                    data = await r.read()
                    expected = end - start + 1
                    # When server returns 200 it ignored Range; we only want the
                    # first `expected` bytes if we asked for a slice. But the
                    # caller will only invoke this when Range works, so if we
                    # see 200 here treat it as a violation and retry.
                    if r.status == 200 and len(data) != expected:
                        raise RuntimeError("server ignored Range request")
                    if len(data) != expected:
                        raise RuntimeError(
                            f"short chunk: got {len(data)} expected {expected}"
                        )
                    return data
                if r.status in (429, 500, 502, 503, 504):
                    last_err = RuntimeError(f"HTTP {r.status}")
                else:
                    raise RuntimeError(f"HTTP {r.status}")
        except (aiohttp.ClientError, asyncio.TimeoutError, RuntimeError) as e:
            last_err = e
        # Backoff before the next attempt.
        await asyncio.sleep(CHUNK_BACKOFF_BASE * (2 ** attempt))
    raise RuntimeError(f"chunk {start}-{end} failed after retries: {last_err}")


# ---------------------- Streaming download generators --------------------- #


async def _stream_single(
    session: aiohttp.ClientSession, url: str, headers: dict
) -> AsyncIterator[bytes]:
    """Plain single-stream GET (fallback when Range isn't supported)."""
    timeout = aiohttp.ClientTimeout(
        connect=CONNECT_TIMEOUT, sock_read=READ_TIMEOUT, total=None
    )
    async with session.get(
        url, headers=headers, timeout=timeout, allow_redirects=True
    ) as r:
        if r.status >= 400:
            raise RuntimeError(f"origin returned HTTP {r.status}")
        async for chunk in r.content.iter_chunked(256 * 1024):
            if chunk:
                yield chunk


async def _stream_parallel(
    session: aiohttp.ClientSession,
    url: str,
    headers: dict,
    total: int,
    connections: int,
) -> AsyncIterator[bytes]:
    """Parallel ranged download, chunks emitted in order."""
    # Build the list of byte ranges.
    ranges: list[tuple[int, int]] = []
    start = 0
    while start < total:
        end = min(start + CHUNK_SIZE - 1, total - 1)
        ranges.append((start, end))
        start = end + 1
    n = len(ranges)

    in_flight: dict[int, asyncio.Task[bytes]] = {}
    look_ahead = max(connections, 1)

    def schedule(emit_idx: int) -> None:
        # Keep `look_ahead` chunks in-flight starting from emit_idx.
        upper = min(n, emit_idx + look_ahead)
        for i in range(emit_idx, upper):
            if i not in in_flight:
                s, e = ranges[i]
                in_flight[i] = asyncio.create_task(
                    _fetch_range(session, url, headers, s, e)
                )

    schedule(0)
    try:
        for i in range(n):
            task = in_flight.pop(i)
            data = await task
            # Schedule the next batch BEFORE yielding so the network stays busy
            # while the client is consuming the buffer.
            schedule(i + 1)
            yield data
    finally:
        for t in in_flight.values():
            t.cancel()


async def stream_download(
    url: str,
    *,
    referer: str | None = None,
    extra_headers: dict | None = None,
    connections: int = DEFAULT_CONNECTIONS,
) -> tuple[AsyncIterator[bytes], int | None, str | None]:
    """High-level entry point.

    Returns: (async byte iterator, total_size_or_None, content_type_or_None).
    The caller is responsible for setting Content-Length / Content-Type on the
    HTTP response if the size is known.
    """
    connections = max(1, min(connections, MAX_CONNECTIONS))
    headers = _build_headers(extra_headers, referer)

    # One session per download. aiohttp will pool TCP connections within it.
    # Use certifi's CA bundle so TLS verification works on minimal images.
    ssl_ctx = ssl.create_default_context(cafile=certifi.where())
    connector = aiohttp.TCPConnector(
        limit=connections + 4,
        limit_per_host=connections + 4,
        ttl_dns_cache=300,
        force_close=False,
        enable_cleanup_closed=True,
        ssl=ssl_ctx,
    )
    session = aiohttp.ClientSession(
        connector=connector,
        timeout=aiohttp.ClientTimeout(connect=CONNECT_TIMEOUT, total=None),
        auto_decompress=False,
    )

    try:
        info = await probe(session, url, headers)
    except Exception as e:
        await session.close()
        raise RuntimeError(f"probe failed: {e}") from e

    use_parallel = (
        info.accepts_range
        and info.total_size is not None
        and info.total_size >= PARALLEL_THRESHOLD
    )

    log.info(
        "download url=%s total=%s range=%s parallel=%s conns=%d",
        url, info.total_size, info.accepts_range, use_parallel, connections,
    )

    async def gen() -> AsyncIterator[bytes]:
        try:
            if use_parallel:
                async for c in _stream_parallel(
                    session, info.final_url, headers,
                    info.total_size, connections,
                ):
                    yield c
            else:
                async for c in _stream_single(session, info.final_url, headers):
                    yield c
        finally:
            await session.close()

    return gen(), info.total_size, info.content_type
