"""Mock-based unit tests for the three host extractors.

Patches `app.hosts.base.api_request` to simulate the upstream API responses
so we exercise the full resolve/ticket/download path without real credentials.
"""
import asyncio, sys, os, json, hashlib
from unittest.mock import patch, AsyncMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.hosts import find_host, CredentialsRequiredError
from app.hosts.rapidgator import RapidgatorHost
from app.hosts.keep2share import Keep2ShareHost
from app.hosts.onefichier import OneFichierHost
from app import extractor as extractor_mod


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


async def main():
    # --- Rapidgator: simulate full flow ---
    seq = [
        # 1. /user/login
        {"response": {"token": "TOK_RG"}, "status": 200},
        # 2. /file/info
        {"response": {"filename": "Movie.mkv", "size": 1234567}, "status": 200},
        # 3. /file/download
        {"response": {"download_url": "https://pr1.rapidgator.net/edge/abcd"}, "status": 200},
    ]
    async def fake(*args, **kwargs):
        return seq.pop(0)
    with patch("app.hosts.rapidgator.api_request", side_effect=fake):
        info = await extractor_mod.extract(
            "https://rapidgator.net/file/abc/Movie.mkv",
            {"Rapidgator": {"login":"x@y.z","password":"pw"}},
        )
    check("rapidgator kind=hosted", info.get("kind") == "hosted", info)
    check("rapidgator title", info.get("title") == "Movie.mkv", info)
    check("rapidgator size", info.get("size") == 1234567, info)
    check("rapidgator ext", info.get("ext") == "mkv", info)
    check("rapidgator host name", info.get("host") == "Rapidgator", info)
    check("rapidgator resolved url", info["_resolved"]["url"].startswith("https://pr1.rapidgator.net/"), info["_resolved"])
    check("rapidgator referer", info["_resolved"]["referer"] == "https://rapidgator.net/", info["_resolved"])

    # --- Keep2Share ---
    seq = [
        {"status":"success", "auth_token":"TOK_K2S"},
        {"status":"success", "files":[{"name":"clip.mp4","size":987654,"is_available":True}]},
        {"status":"success", "url":"https://cdn.keep2share.cc/abcdef/clip.mp4"},
    ]
    async def fake2(*args, **kwargs):
        return seq.pop(0)
    with patch("app.hosts.keep2share.api_request", side_effect=fake2):
        info = await extractor_mod.extract(
            "https://k2s.cc/file/abcdef0123456789/clip.mp4",
            {"Keep2Share": {"username":"x","password":"pw"}},
        )
    check("k2s kind=hosted", info.get("kind") == "hosted", info)
    check("k2s title", info.get("title") == "clip.mp4", info)
    check("k2s size", info.get("size") == 987654, info)
    check("k2s ext", info.get("ext") == "mp4", info)
    check("k2s resolved url", info["_resolved"]["url"].startswith("https://cdn.keep2share.cc/"), info["_resolved"])

    # --- 1fichier ---
    seq = [{"status":"OK", "url":"https://x42-i456.1fichier.com/c123/file.zip"}]
    async def fake3(*args, **kwargs):
        return seq.pop(0)
    with patch("app.hosts.onefichier.api_request", side_effect=fake3):
        info = await extractor_mod.extract(
            "https://1fichier.com/?abc123def456",
            {"1fichier": {"api_key":"PREMIUM_KEY"}},
        )
    check("1fichier kind=hosted", info.get("kind") == "hosted", info)
    check("1fichier resolved url", info["_resolved"]["url"].endswith("/file.zip"), info["_resolved"])

    # --- Login failure path: rapidgator API returns error ---
    async def fake_fail(*args, **kwargs):
        return {"response":{"error":"Invalid login"}, "status":401, "details":"bad"}
    with patch("app.hosts.rapidgator.api_request", side_effect=fake_fail):
        try:
            await extractor_mod.extract(
                "https://rapidgator.net/file/x",
                {"Rapidgator": {"login":"a","password":"b"}},
            )
            check("rapidgator login fail raises", False, "no exception")
        except RuntimeError as e:
            check("rapidgator login fail raises RuntimeError", "Rapidgator login failed" in str(e), str(e))

    # --- 1fichier API key missing: should produce credentials_required ---
    info = await extractor_mod.extract("https://1fichier.com/?xyz")
    check("1fichier no key → credentials_required", info.get("kind") == "credentials_required", info)


asyncio.run(main())
print()
print(f"== {passes} passed, {len(fails)} failed ==")
sys.exit(1 if fails else 0)
