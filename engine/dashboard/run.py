"""One process group for Render: runs the dry-run engine (+ liquidations strategy) AND serves the dashboard.
   python engine/dashboard/run.py            # engine + dashboard (what Render runs)
   python engine/dashboard/run.py --no-engine  # dashboard only (when the engine already runs elsewhere)
Never touches any key file. The engine in this repo is dry-run only."""
import os, subprocess, sys, threading, time
HERE = os.path.dirname(os.path.abspath(__file__)); ENGINE_DIR = os.path.abspath(os.path.join(HERE, ".."))
ROOT = os.path.abspath(os.path.join(ENGINE_DIR, ".."))
DISK = os.environ.get("PERSIST_DIR", "/var/data")      # Render persistent disk mount

def link_data():
    """Render's normal filesystem is wiped on every deploy. Point engine/data at the persistent disk so history survives (no engine edits needed)."""
    if not os.path.isdir(DISK): return
    target = os.path.join(DISK, "engine-data"); os.makedirs(os.path.join(target, "liq"), exist_ok=True)
    d = os.path.join(ENGINE_DIR, "data")
    if os.path.islink(d): return
    if os.path.isdir(d) and os.listdir(d):
        print("engine/data exists and is not empty; leaving it in place", flush=True); return
    if os.path.isdir(d): os.rmdir(d)
    os.symlink(target, d); print(f"engine/data -> {target}", flush=True)
    seed = os.path.join(ENGINE_DIR, "seed", "practice-seed.tar.gz")      # practice history from the box, restored once onto an empty disk
    if os.path.exists(seed) and not os.path.exists(os.path.join(target, "sims.csv")):
        import tarfile
        with tarfile.open(seed) as t: t.extractall(target, filter="data")
        print("restored practice history onto the disk", flush=True)

_PK = None   # the signing key: taken out of this process's environment at start and handed only to the engine child

def engine_loop():
    env = dict(os.environ, ENGINE_STRATEGIES="liquidations", PYTHONUNBUFFERED="1")
    if _PK: env["ARB_BOT_PK"] = _PK
    delay = 5
    while True:
        os.makedirs(os.path.join(ENGINE_DIR, "data"), exist_ok=True)
        t0 = time.time()
        with open(os.path.join(ENGINE_DIR, "data", "engine.log"), "a") as lg:
            lg.write(f"--- supervisor: starting engine {time.strftime('%Y-%m-%d %H:%M:%S')}\n"); lg.flush()
            p = subprocess.Popen([sys.executable, os.path.join(ENGINE_DIR, "engine.py")], cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, errors="replace", bufsize=1)
            for line in p.stdout:          # engine.log on the disk (dashboard heartbeat) + Render's log stream
                lg.write(line); lg.flush(); sys.stdout.write("[engine] " + line); sys.stdout.flush()
            code = p.wait()
        delay = 5 if time.time() - t0 > 120 else min(delay * 2, 120)     # back off on crash loops
        print(f"engine exited ({code}); restarting in {delay}s", flush=True); time.sleep(delay)

if __name__ == "__main__":
    _PK = os.environ.pop("ARB_BOT_PK", None)      # the dashboard/web part never sees it in its environment
    link_data()
    if "--no-engine" not in sys.argv: threading.Thread(target=engine_loop, daemon=True).start()
    sys.path.insert(0, HERE)
    import uvicorn
    uvicorn.run("app:app", app_dir=HERE, host=os.environ.get("HOST", "0.0.0.0"), port=int(os.environ.get("PORT", "8000")), log_level="warning", proxy_headers=True, forwarded_allow_ips="*")
