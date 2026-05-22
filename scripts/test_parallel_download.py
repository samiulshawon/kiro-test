"""Definitively prove the parallel chunked download path runs.

Strategy: serve a 32 MB file from Python's built-in `http.server`, which
supports Range requests since 3.7, and instrument the request handler to
*count Range requests*. After downloading we assert:

  * The file is byte-identical to the source.
  * The downloader issued multiple Range requests (i.e. it ran in parallel
    mode, not single-stream fallback).
"""
import asyncio, hashlib, http.server, os, socketserver, sys, threading, time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.downloader import stream_download, CHUNK_SIZE, PARALLEL_THRESHOLD


SERVE_DIR = "/tmp/tvd_serve"
FILE_NAME = "big.bin"
FILE_PATH = os.path.join(SERVE_DIR, FILE_NAME)
FILE_SIZE = 32 * 1024 * 1024  # 32 MiB → multiple parallel chunks


def make_payload():
    os.makedirs(SERVE_DIR, exist_ok=True)
    if not os.path.exists(FILE_PATH) or os.path.getsize(FILE_PATH) != FILE_SIZE:
        # Pseudo-random but deterministic content.
        with open(FILE_PATH, "wb") as f:
            chunk = os.urandom(1 << 20)  # 1 MiB random
            for _ in range(FILE_SIZE // len(chunk)):
                f.write(chunk)
    h = hashlib.sha256()
    with open(FILE_PATH, "rb") as f:
        while True:
            b = f.read(1 << 16)
            if not b: break
            h.update(b)
    return h.hexdigest()


REQ_LOG: list[tuple[str, str]] = []  # (method, range_header)


class CountingHandler(http.server.BaseHTTPRequestHandler):
    """Tiny HTTP/1.1 handler with proper Range-request support."""
    def log_message(self, *a, **kw): pass

    def _send_file(self, head_only: bool):
        rng = self.headers.get("Range") or ""
        REQ_LOG.append(("HEAD" if head_only else "GET", rng))
        size = os.path.getsize(FILE_PATH)

        start, end = 0, size - 1
        is_range = False
        if rng.startswith("bytes="):
            try:
                s, e = rng[6:].split("-", 1)
                start = int(s) if s else 0
                end = int(e) if e else size - 1
                if 0 <= start <= end < size:
                    is_range = True
                else:
                    self.send_response(416); self.send_header("Content-Range", f"bytes */{size}"); self.end_headers(); return
            except Exception:
                self.send_response(400); self.end_headers(); return

        self.send_response(206 if is_range else 200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if is_range:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if head_only:
            return
        with open(FILE_PATH, "rb") as f:
            f.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                buf = f.read(min(64 * 1024, remaining))
                if not buf: break
                try:
                    self.wfile.write(buf)
                except Exception:
                    return
                remaining -= len(buf)

    def do_HEAD(self): self._send_file(head_only=True)
    def do_GET(self):  self._send_file(head_only=False)


def start_server():
    httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), CountingHandler)
    httpd.allow_reuse_address = True
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port


async def main():
    expected_sha = make_payload()
    httpd, port = start_server()
    try:
        url = f"http://127.0.0.1:{port}/{FILE_NAME}"

        gen, total, ct = await stream_download(url, connections=8)
        sha = hashlib.sha256()
        n = 0
        async for c in gen:
            sha.update(c); n += len(c)

        assert n == total == FILE_SIZE, f"size mismatch n={n} total={total}"
        assert sha.hexdigest() == expected_sha, "SHA-256 mismatch"

        gets_with_range = sum(1 for m, r in REQ_LOG if m == "GET" and r.startswith("bytes="))
        gets_without = sum(1 for m, r in REQ_LOG if m == "GET" and not r)
        heads = sum(1 for m, _ in REQ_LOG if m == "HEAD")

        print(f"Server saw: {heads} HEAD, {gets_with_range} GET-with-Range, {gets_without} GET-without")
        print(f"File size: {FILE_SIZE / 1024 / 1024:.0f} MiB, expected ≈ {FILE_SIZE // CHUNK_SIZE} parallel chunks")
        print(f"PARALLEL_THRESHOLD: {PARALLEL_THRESHOLD/1024/1024:.0f} MiB → file {'≥' if FILE_SIZE >= PARALLEL_THRESHOLD else '<'} threshold")

        assert heads >= 1, "expected a HEAD probe"
        assert gets_with_range >= 4, (
            f"parallel path didn't run — only {gets_with_range} ranged GETs"
        )
        assert gets_without == 0, "single-stream GET issued; parallel path didn't run"

        print("PASS bytes match source SHA-256")
        print(f"PASS parallel path verified: {gets_with_range} concurrent ranged GETs")
    finally:
        httpd.shutdown()


asyncio.run(main())
