# Turbo Video Downloader

A high-speed downloader that uses **multi-connection parallel chunked downloads** (HTTP Range requests, similar to IDM / aria2) to maximize throughput. It pulls direct URLs from:

- **yt-dlp** for 1000+ video sites (YouTube, Vimeo, …) with quality selection
- **Direct media URLs** (`.mp4`, `.mkv`, `.webm`, …) — no extraction needed
- **File hosts** (Rapidgator, Keep2Share, 1fichier) via their official premium APIs

## Speed Features

- **Parallel chunked download**: 8-16 simultaneous HTTP Range connections (configurable). Aggregates bandwidth across connections so single-connection rate-limits on the source don't cap you.
- **Streaming proxy**: chunks are merged in order and streamed straight to the browser. No waiting for the whole file to land on the server first.
- **Smart probe**: HEAD first; if `Accept-Ranges` is missing or absent, falls back to a 1-byte ranged GET to verify Range support definitively (catches origins that support Range but don't advertise it on HEAD).
- **TCP connection reuse / pooling** via `aiohttp` keep-alive.
- **Optimal chunk size** (4 MiB default) — large enough to amortize request overhead, small enough to keep all workers busy.
- **Automatic fallback** to single-stream when origin truly doesn't support Range.
- **No transcoding** — bytes go straight through.
- **`Accept-Encoding: identity`** — origins don't waste CPU gzipping video.

## File-host support

Free downloads on file hosts intentionally include CAPTCHAs, wait timers and bandwidth caps; those cannot be lifted from the client side. So this app integrates with the **official premium APIs** of each host:

| Host | Auth required | Domains |
|---|---|---|
| Rapidgator | email + password (+ optional 2FA) | rapidgator.net, rg.to |
| Keep2Share | username + password | k2s.cc, keep2share.cc |
| 1fichier | API key (premium account) | 1fichier.com + aliases |

The flow is:

1. UI detects the host from the URL and shows a credentials form for that host (you can save the credentials in the browser's localStorage).
2. Backend calls the host's official API to obtain a signed, range-capable direct download URL.
3. That URL is wrapped in an opaque ticket and handed to the parallel chunked downloader — the credentials never travel through the download endpoint.

With premium credentials, the host returns URLs that allow concurrent connections at full bandwidth — so the parallel downloader fully saturates whatever the host gives you.

## Quality Selection

When the source supports multiple qualities (YouTube, Vimeo, etc.), the UI lets you pick a format. Direct file links and file-host URLs skip extraction and go straight to the parallel downloader.

## Common Issues Handled

| Problem | Handling |
|---|---|
| Origin doesn't advertise `Accept-Ranges` on HEAD | Verified by 1-byte ranged GET probe |
| Origin truly doesn't support Range | Falls back to single-stream download |
| 403 / hotlink protection | User-Agent + Referer + Origin headers |
| Connection dropped mid-chunk | Per-chunk retry with exponential backoff |
| Rate-limited (429) | Exponential backoff + retry |
| Redirects | Followed automatically |
| HLS/DASH manifests | Detected and flagged in UI |
| Geo-blocked / private / login-required | Mapped to clear UI errors |
| File-host needs credentials | UI prompts; values can be saved per-host |
| Filename / extension unknown | Inferred from `Content-Type` / URL |
| Unicode filenames | RFC 5987 encoded in `Content-Disposition` |
| TLS on minimal images | `certifi` CA bundle |

## Run

```bash
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open <http://localhost:8000> — paste any URL, optionally pick a quality / enter host credentials, click **Download**.

### Optional environment variables

You can pre-configure host credentials via env vars instead of typing them into the UI:

```
RAPIDGATOR_LOGIN=...
RAPIDGATOR_PASSWORD=...
K2S_USERNAME=...
K2S_PASSWORD=...
ONEFICHIER_API_KEY=...
```

## API

- `GET  /api/hosts` → list of supported file hosts and their credential fields.
- `POST /api/extract` — body: `{ "url": "...", "credentials": { "Rapidgator": { ... } } }`
  Returns one of:
  - `{ kind: "credentials_required", host, fields, hint }`
  - `{ kind: "direct"   | "hosted", title, filename_base, ext, ticket, ... }`
  - `{ kind: "extracted", title, formats: [{ ticket, label, ext, ... }] }`
- `GET  /api/download?ticket=...&filename=...&ext=...&connections=N` — streams the file via parallel chunking. Tickets expire after 1 hour.

## Tests

```bash
.venv/bin/python scripts/test_e2e.py             # live HTTP, full surface
.venv/bin/python scripts/test_hosts_mock.py      # host extractors with mocked APIs
.venv/bin/python scripts/test_hosted_download.py # hosted-flow + ticket + downloader
.venv/bin/python scripts/test_parallel_download.py # proves parallel path runs
```
