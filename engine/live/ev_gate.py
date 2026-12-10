"""EV gate for live arbitrage attempts (added 2026-12-10 after the first live day).

Why: on 2026-12-10 the live bot sent 73 arb txs, 8 landed, net -$0.51.  Offline sims (644 candidates, same period) say the same:
only ~11% of 'profitable' gaps are still open when a tx sent now can land (2 blocks later), and that rate is LOWER for bigger gaps.
Every slice had negative expected value.  So a live attempt is only allowed when the *measured* persistence of that route says
    EV = p * net_if_it_lands - (1-p) * revert_cost   >=  EV_MIN_USD     and    p >= EV_MIN_P
where p is a shrunk (towards the global rate) share of past candidates on the same route whose sim was still profitable 2 blocks
later (the engine measures that for EVERY candidate, sent or not, so the gate keeps learning without spending gas).
Unknown routes (too little history) are not traded.  The gate only ever removes attempts; it never loosens a sender limit.
"""
import os, csv, collections, threading, time

EV_MIN_USD = float(os.environ.get("EV_MIN_USD", "0.002"))        # required expected profit per attempt
EV_MIN_P = float(os.environ.get("EV_MIN_P", "0.35"))              # required (shrunk) persistence
EV_PRIOR_W = float(os.environ.get("EV_PRIOR_W", "8"))             # weight of the global rate in the shrinkage
EV_MIN_N_CYCLE = int(os.environ.get("EV_MIN_N_CYCLE", "6"))       # history needed on the exact route
EV_MIN_N_PATH = int(os.environ.get("EV_MIN_N_PATH", "12"))        # ... or on the token path
EV_WINDOW = int(os.environ.get("EV_WINDOW", "200"))               # most recent candidates kept per key
MAX_PER_CYCLE_HOUR = int(os.environ.get("EV_MAX_PER_CYCLE_HOUR", "4"))   # live attempts per route per hour
BLACKLIST = [s.strip().lower() for s in os.environ.get("EV_BLACKLIST", "0xc0ed").split(",") if s.strip()]  # pool 0xc0ed888a... always reverts with 'IG'
MIN_NET = float(os.environ.get("EV_SEED_MIN_NET", "0.001"))       # same threshold the engine uses (config.MIN_NET_USD)

_L = threading.Lock()
_cyc = collections.defaultdict(lambda: collections.deque(maxlen=EV_WINDOW))
_path = collections.defaultdict(lambda: collections.deque(maxlen=EV_WINDOW))
_glob = collections.deque(maxlen=2000)
_sent = collections.defaultdict(list)
CNT = collections.Counter()

def _path_of(label): return label.partition(" | ")[0]

def record(label, ok2):
    with _L:
        v = 1 if ok2 else 0
        _cyc[label].append(v); _path[_path_of(label)].append(v); _glob.append(v)

def seed(csv_path, log=print):
    n = 0
    try:
        with open(csv_path, newline="") as f:
            for r in csv.DictReader(f):
                try:
                    if r["sim_ok"] != "1" or float(r["net_usd"]) <= MIN_NET: continue
                    record(r["cycle"], r["plus2_ok"] == "1"); n += 1
                except Exception: continue
    except FileNotFoundError: pass
    g = (sum(_glob) / len(_glob)) if _glob else 0.0
    log(f"EVGATE active: seeded {n} candidates, {len(_cyc)} routes, global persistence {g:.1%}; need EV>=${EV_MIN_USD} and p>={EV_MIN_P}; "
        f"max {MAX_PER_CYCLE_HOUR}/route/h; blacklist {BLACKLIST}")

def _p(h, g):
    return (sum(h) + g * EV_PRIOR_W) / (len(h) + EV_PRIOR_W)

def check(label, net, cost):
    """-> (allowed, reason).  net = sim profit after gas if it lands; cost = gas lost if it reverts."""
    low = label.lower()
    for b in BLACKLIST:
        if b in low: CNT["blk_blacklist"] += 1; return False, "blacklisted pool " + b
    with _L:
        g = (sum(_glob) / len(_glob)) if _glob else 0.0
        h = _cyc.get(label)
        if h is not None and len(h) >= EV_MIN_N_CYCLE: p = _p(h, g); key = f"route n={len(h)}"
        else:
            h = _path.get(_path_of(label))
            if h is not None and len(h) >= EV_MIN_N_PATH: p = _p(h, g); key = f"path n={len(h)}"
            else: CNT["blk_unknown"] += 1; return False, "not enough history"
        ev = p * net - (1 - p) * cost
        if p < EV_MIN_P: CNT["blk_p"] += 1; return False, f"persistence {p:.0%} < {EV_MIN_P:.0%} ({key})"
        if ev < EV_MIN_USD: CNT["blk_ev"] += 1; return False, f"EV ${ev:.4f} < ${EV_MIN_USD} ({key}, p={p:.0%})"
        now = time.time(); s = [t for t in _sent[label] if now - t < 3600]
        if len(s) >= MAX_PER_CYCLE_HOUR: CNT["blk_cap"] += 1; _sent[label] = s; return False, "per-route hourly cap"
        s.append(now); _sent[label] = s
    CNT["passed"] += 1
    return True, f"EV ${ev:.4f} p={p:.0%} ({key})"
