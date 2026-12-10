"""Kenzo's trading-bot dashboard: tiny FastAPI app (read-only). Serves the PWA and a JSON API from the engine's output files."""
import hashlib, hmac, json, os, secrets, time, threading, urllib.parse
import requests
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
import data

HERE = os.path.dirname(os.path.abspath(__file__)); STATIC = os.path.join(HERE, "static")
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
COOKIE = "kb_session"; MAX_AGE = 30 * 86400

def _load_password():
    pw = os.environ.get("DASHBOARD_PASSWORD")
    if pw: return pw.strip()
    try: return open(os.path.join(ROOT, "secrets", "dashboard_password.txt")).read().strip()
    except OSError: return None
PASSWORD = _load_password()
if not PASSWORD: raise SystemExit("Set DASHBOARD_PASSWORD (or create secrets/dashboard_password.txt). Refusing to start without a password.")
SECRET = (os.environ.get("SESSION_SECRET") or hmac.new(PASSWORD.encode(), b"kb-dashboard-session-v1", hashlib.sha256).hexdigest()).encode()

def _sign(exp): return hmac.new(SECRET, str(exp).encode(), hashlib.sha256).hexdigest()
def make_cookie():
    exp = int(time.time()) + MAX_AGE; return f"{exp}.{_sign(exp)}"
def valid_cookie(v):
    try:
        exp, sig = v.split(".", 1)
        return int(exp) > time.time() and hmac.compare_digest(sig, _sign(int(exp)))
    except Exception: return False
def authed(req: Request): return valid_cookie(req.cookies.get(COOKIE, ""))

FAILS = {}   # ip -> [timestamps]
def _ip(req):
    return (req.headers.get("x-forwarded-for", "").split(",")[0].strip() or (req.client.host if req.client else "?"))
def _locked(ip):
    t = [x for x in FAILS.get(ip, []) if time.time() - x < 600]; FAILS[ip] = t; return len(t) >= 5

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

@app.middleware("http")
async def headers(req: Request, call_next):
    p = req.url.path
    if p.startswith("/api/") and not authed(req): return JSONResponse({"error": "login required"}, status_code=401, headers={"Cache-Control": "no-store"})
    r = await call_next(req)
    r.headers["X-Frame-Options"] = "DENY"; r.headers["X-Content-Type-Options"] = "nosniff"; r.headers["Referrer-Policy"] = "no-referrer"
    r.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; form-action 'self'"
    if p.startswith("/api/") or p in ("/", "/login", "/sw.js"): r.headers["Cache-Control"] = "no-store" if p != "/sw.js" else "no-cache"
    return r

def _page(name): return open(os.path.join(STATIC, name), encoding="utf-8").read()

@app.get("/login")
def login_page(req: Request, bad: int = 0):
    if authed(req): return RedirectResponse("/", 303)
    html = _page("login.html").replace("{{MSG}}", "Wrong password." if bad == 1 else ("Too many tries. Wait 10 minutes." if bad == 2 else ""))
    return HTMLResponse(html)

@app.post("/login")
async def login(req: Request):
    ip = _ip(req)
    if _locked(ip): return RedirectResponse("/login?bad=2", 303)
    form = urllib.parse.parse_qs((await req.body()).decode(errors="ignore")[:2000])
    given = (form.get("password") or [""])[0].strip()
    if hmac.compare_digest(hashlib.sha256(given.encode()).digest(), hashlib.sha256(PASSWORD.encode()).digest()):
        FAILS.pop(ip, None)
        r = RedirectResponse("/", 303)
        https = req.headers.get("x-forwarded-proto", req.url.scheme) == "https"
        r.set_cookie(COOKIE, make_cookie(), max_age=MAX_AGE, httponly=True, secure=https, samesite="lax", path="/")
        return r
    FAILS.setdefault(ip, []).append(time.time()); time.sleep(1.0)
    return RedirectResponse("/login?bad=1", 303)

@app.post("/logout")
def logout():
    r = RedirectResponse("/login", 303); r.delete_cookie(COOKIE, path="/"); return r

@app.get("/")
def index(req: Request):
    if not authed(req): return RedirectResponse("/login", 303)
    return HTMLResponse(_page("index.html"))

# public PWA files (contain nothing private)
@app.get("/manifest.json")
def manifest(): return FileResponse(os.path.join(STATIC, "manifest.json"), media_type="application/manifest+json")
@app.get("/sw.js")
def sw(): return FileResponse(os.path.join(STATIC, "sw.js"), media_type="application/javascript")
@app.get("/static/{name:path}")
def static(name: str):
    p = os.path.abspath(os.path.join(STATIC, name))
    if not p.startswith(STATIC + os.sep) or not os.path.isfile(p) or name in ("index.html",): return Response(status_code=404)
    return FileResponse(p, headers={"Cache-Control": "public, max-age=300"})
@app.get("/healthz")
def healthz(): return {"ok": True}

# ------------------------------------------------------------------ API (login required, read-only)
_bal = {"t": 0, "v": None, "err": None}; _bl = threading.Lock()
def wallet_balance():
    with _bl:
        if time.time() - _bal["t"] < 20 and _bal["v"] is not None: return dict(eth=_bal["v"], err=None, cached=True)
        try:
            j = requests.post("https://mainnet.base.org", json={"jsonrpc": "2.0", "id": 1, "method": "eth_getBalance", "params": [data.WALLET, "latest"]}, timeout=6).json()
            _bal.update(t=time.time(), v=int(j["result"], 16) / 1e18, err=None)
        except Exception as e:
            _bal["err"] = str(e)[:80]
        return dict(eth=_bal["v"], err=_bal["err"], cached=False)

@app.get("/api/state")
def api_state():
    s = data.state(); s["wallet"].update(wallet_balance()); return s
@app.get("/api/trades")
def api_trades(strategy: str = "arbitrage", limit: int = 100):
    if strategy not in data.STRAT: return JSONResponse({"error": "unknown strategy"}, 400)
    return dict(trades=data.trades(strategy, max(1, min(limit, 500))))
@app.get("/api/feed")
def api_feed(limit: int = 60): return dict(events=data.feed(max(1, min(limit, 200))))

@app.post("/api/control")
async def api_control(req: Request):
    """Pause/resume flag. Writes engine/data/control.json. It cannot move funds or sign anything."""
    if req.headers.get("x-requested-with") != "kb-dashboard": return JSONResponse({"error": "bad request"}, 400)
    if os.environ.get("KILLSWITCH_ENABLED") != "1":
        return JSONResponse({"error": "The kill switch is disabled: the engine does not read the pause flag yet (nothing live to pause)."}, 409)
    b = await req.json(); k = b.get("strategy"); paused = bool(b.get("paused"))
    if k not in data.STRAT: return JSONResponse({"error": "unknown strategy"}, 400)
    p = os.path.join(data.DATA, "control.json")
    try: cur = json.load(open(p))
    except Exception: cur = {}
    cur[k] = {"paused": paused, "at": time.time()}
    tmp = p + ".tmp"; json.dump(cur, open(tmp, "w")); os.replace(tmp, p)
    return {"ok": True, "flags": cur}
