"""End-to-end smoke tests against a live local server."""
import asyncio, subprocess, time, urllib.request, urllib.error, json, os, signal, hashlib, sys
from urllib.parse import urlencode

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

proc = subprocess.Popen(
    ['.venv/bin/uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8765', '--log-level', 'warning'],
    cwd=APP_DIR,
    stdout=open('/tmp/uv.log','wb'), stderr=subprocess.STDOUT, start_new_session=True,
)

def http_get(path, timeout=30):
    return urllib.request.urlopen(f'http://127.0.0.1:8765{path}', timeout=timeout)

def http_post(path, body, timeout=30):
    req = urllib.request.Request(
        f'http://127.0.0.1:8765{path}',
        data=json.dumps(body).encode(),
        headers={'Content-Type':'application/json'},
    )
    return urllib.request.urlopen(req, timeout=timeout)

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

try:
    for _ in range(60):
        time.sleep(0.25)
        try:
            http_get('/api/health'); break
        except Exception:
            pass

    # 1) /api/hosts
    hosts = json.loads(http_get('/api/hosts').read())
    names = sorted(h['name'] for h in hosts)
    check("hosts list", names == ['1fichier', 'Keep2Share', 'Rapidgator'], names)

    # 2-4) file hosts without creds → credentials_required (200 OK)
    cases = [
        ('https://rapidgator.net/file/3e1cb3f6de8b2ea51d1787f9c07a92f2', 'Rapidgator'),
        ('https://k2s.cc/file/abcdef0123456789/test.mp4', 'Keep2Share'),
        ('https://1fichier.com/?abc123def456', '1fichier'),
    ]
    for url, expected_host in cases:
        body = json.loads(http_post('/api/extract', {'url': url}).read())
        check(
            f"{expected_host} no-creds → credentials_required",
            body.get('kind') == 'credentials_required' and body.get('host') == expected_host,
            body,
        )

    # 5) field shapes
    body = json.loads(http_post('/api/extract', {'url':'https://rapidgator.net/file/x'}).read())
    field_keys = sorted(f['key'] for f in body.get('fields', []))
    check("rapidgator fields", field_keys == ['login', 'password', 'twofa'], field_keys)

    # 6) Direct download via ticket (regression)
    target = 'https://download.samplelib.com/mp4/sample-5s.mp4'
    info = json.loads(http_post('/api/extract', {'url': target}).read())
    check("direct extract kind=direct", info.get('kind') == 'direct', info)
    check("direct ticket present", isinstance(info.get('ticket'), str) and len(info['ticket']) >= 16, info.get('ticket'))
    check("no _resolved leak", '_resolved' not in info, list(info.keys()))

    ticket = info['ticket']
    qs = urlencode({'ticket':ticket, 'filename':info['filename_base'], 'ext':info['ext'], 'connections':'8'})
    t0=time.time(); r = http_get(f'/api/download?{qs}', timeout=90)
    cl = int(r.headers.get('Content-Length') or 0)
    cd = r.headers.get('Content-Disposition') or ''
    sha = hashlib.sha256(); n = 0
    while True:
        c = r.read(64*1024)
        if not c: break
        sha.update(c); n += len(c)
    el = time.time()-t0
    check("download size = Content-Length", cl == n == 2848208, f"cl={cl} n={n}")
    check("download SHA256 matches", sha.hexdigest()[:16] == '05bd857af7f70bf5', sha.hexdigest())
    check("Content-Disposition has filename", 'sample' in cd, cd)
    print(f"     speed: {n/el/1024/1024:.2f} MB/s in {el:.2f}s ({cl} bytes)")

    # 7) Bad / unknown ticket → 410
    bad_ok = False
    try:
        http_get('/api/download?ticket=xxxxxxxxxxxxxxxxxxxx')
    except urllib.error.HTTPError as e:
        bad_ok = (e.code == 410)
    check("unknown ticket → 410", bad_ok)

    # 8) Non-http URL → 400
    err_ok = False
    try:
        http_post('/api/extract', {'url':'ftp://nope'})
    except urllib.error.HTTPError as e:
        err_ok = (e.code == 400)
    check("non-http URL → 400", err_ok)

    # 9) Rapidgator with bogus creds — login API call should fail → 422
    rsp_ok = False; body = ''
    try:
        http_post('/api/extract', {
            'url': 'https://rapidgator.net/file/3e1cb3f6de8b2ea51d1787f9c07a92f2',
            'credentials': {'Rapidgator': {'login':'fake@example.com', 'password':'definitelywrong'}},
        }, timeout=45)
    except urllib.error.HTTPError as e:
        rsp_ok = (e.code == 422)
        body = e.read()[:400].decode()
    check("rapidgator bogus creds → 422", rsp_ok, body)

finally:
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        proc.wait(timeout=5)
    except Exception:
        pass

print()
print(f"== {passes} passed, {len(fails)} failed ==")
sys.exit(1 if fails else 0)
