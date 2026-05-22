# Turbo Video Downloader

A high-speed video downloader that uses **multi-connection parallel chunked downloads** (HTTP Range requests, similar to IDM / aria2) to maximize throughput, plus **yt-dlp** to extract direct download URLs and available qualities from 1000+ sites.

## Speed Features

- **Parallel chunked download**: 8-16 simultaneous HTTP Range connections (configurable). Aggregates bandwidth across connections so single-connection rate-limits on the source don't cap you.
- **Streaming proxy**: chunks are merged in order and streamed straight to the browser. No waiting for the whole file to land on the server first.
- **TCP connection reuse / pooling** via `aiohttp` keep-alive.
- **Optimal chunk size** (4 MB default) — large enough to amortize request overhead, small enough to keep all workers busy.
- **Automatic fallback** to single-stream when the origin doesn't support `Range`.
- **No transcoding** — bytes go straight through.
- **HLS / DASH** segments fetched in parallel via yt-dlp's segment downloader.

## Quality Selection

When the source supports multiple qualities (YouTube, Vimeo, etc.), the UI lets you pick a format. Direct file links (`.mp4`, `.mkv`, ...) skip extraction and go straight to the parallel downloader.

## Common Issues Handled

| Problem | Handling |
|---|---|
| Origin doesn't support Range requests | Falls back to single-stream download |
| 403 / hotlink protection | User-Agent + Referer headers spoofed |
| Connection dropped mid-chunk | Automatic per-chunk retry with backoff |
| Rate-limited (429) | Exponential backoff + retry |
| Redirects | Followed automatically |
| HLS/DASH manifests | Detected and routed through yt-dlp |
| Geo-blocked | Clear error surfaced to UI |
| Filename / extension unknown | Inferred from `Content-Type` / URL |
| Unicode filenames | RFC 5987 encoded in `Content-Disposition` |

## Run

```bash
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open http://localhost:8000 — paste a video URL, optionally pick a quality, click **Download**.

## API

- `POST /api/extract` — body: `{ "url": "..." }` → returns available formats or marks the URL as a direct link.
- `GET  /api/download?url=...&format_id=...&filename=...` — streams the file with parallel chunking.
