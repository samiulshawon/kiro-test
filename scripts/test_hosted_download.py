"""Full integration: mock Rapidgator API → ticket → parallel download.

We patch only the host's `api_request` calls. The mocked Rapidgator API
hands back a *real* range-capable URL (sample MP4), and we drive the rest
of the stack — ticket issuance, /api/download, parallel chunked downloader
— exactly as it would run in production with a real premium account.
"""
import asyncio, sys, os, json, hashlib, time
from urllib.parse import urlencode
from unittest.mock import patch
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.main import app

REAL_DIRECT = "https://download.samplelib.com/mp4/sample-5s.mp4"
EXPECTED_HASH16 = "05bd857af7f70bf5"
EXPECTED_SIZE = 2848208


async def fake_rapidgator(method, url, **kwargs):
    if "/user/login" in url:
        return {"response": {"token": "FAKE_TOKEN"}, "status": 200}
    if "/file/info" in url:
        return {"response": {"filename": "sample-5s.mp4", "size": EXPECTED_SIZE}, "status": 200}
    if "/file/download" in url:
        return {"response": {"download_url": REAL_DIRECT}, "status": 200}
    raise AssertionError(f"unexpected api_request: {method} {url}")


passes = 0
fails = []
def check(label, cond, detail=""):
    global passes
    if cond:
        passes += 1
        print(f"PASS {label}")
    else:
        fails.append((label, detail))
        print(f"FAIL {label}: {detail}")


client = TestClient(app)

with patch("app.hosts.rapidgator.api_request", side_effect=fake_rapidgator):
    r = client.post("/api/extract", json={
        "url": "https://rapidgator.net/file/abc123/sample-5s.mp4",
        "credentials": {"Rapidgator": {"login":"u","password":"p"}},
    })
    check("extract status 200", r.status_code == 200, r.text[:200])
    info = r.json()
    check("kind=hosted", info.get("kind") == "hosted", info)
    check("host=Rapidgator", info.get("host") == "Rapidgator", info)
    check("ticket present", isinstance(info.get("ticket"), str), info)
    check("size echoed back", info.get("size") == EXPECTED_SIZE, info)
    check("no _resolved leak", "_resolved" not in info, list(info.keys()))
    check("no url leak", "url" not in info or info.get("url") is None, info.get("url"))

ticket = info["ticket"]
qs = urlencode({"ticket":ticket, "filename":info["filename_base"], "ext":info["ext"], "connections":"8"})

t0 = time.time()
with client.stream("GET", f"/api/download?{qs}") as resp:
    check("download status 200", resp.status_code == 200, resp.status_code)
    cl = int(resp.headers.get("content-length") or 0)
    cd = resp.headers.get("content-disposition") or ""
    sha = hashlib.sha256()
    n = 0
    for chunk in resp.iter_bytes(chunk_size=64 * 1024):
        sha.update(chunk)
        n += len(chunk)
el = time.time() - t0
check("downloaded bytes match Content-Length", cl == n == EXPECTED_SIZE, f"cl={cl} n={n}")
check("downloaded SHA matches reference", sha.hexdigest()[:16] == EXPECTED_HASH16, sha.hexdigest())
check("Content-Disposition includes filename", "sample" in cd, cd)
print(f"     {n/el/1024/1024:.2f} MB/s end-to-end (Rapidgator-mock + parallel downloader)")

print()
print(f"== {passes} passed, {len(fails)} failed ==")
sys.exit(1 if fails else 0)
