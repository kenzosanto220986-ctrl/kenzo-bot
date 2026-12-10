"""Read-only aggregation of what the engine writes (CSV / JSON in engine/data). Never touches keys or the wallet file."""
import csv, json, os, re, time, threading, collections
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.abspath(os.path.join(HERE, ".."))
DATA = os.environ.get("ENGINE_DATA_DIR", os.path.join(ENGINE, "data"))
LIQ = os.path.join(DATA, "liq")
ATH = ZoneInfo("Europe/Athens")
LOSS_LIMIT = {"arbitrage": 3.00, "liquidations": 3.00}      # mirrors engine/config.py and liq_config.py (MAX_LOSS_PER_DAY_USD)
WALLET = os.environ.get("BOT_WALLET_ADDRESS", "0x43c15F28D0648772818f6E9F4A020cABCc245dDe")

KNOWN_FACTORY = {"0x3312": "Uniswap V3", "0x0bfb": "PancakeSwap V3", "0x5e7b": "Aerodrome Slipstream", "0xc35d": "SushiSwap V3", "0x8909": "Uniswap V2"}
def pool_name(label):
    l = label.strip()
    m = re.match(r"(?:NEW-)?(UniV4|UniV3|UniV2|PancakeV3|V3|V2fork|Aerodrome[-\w]*|AeroCL)(?:-(0x[0-9a-f]{4}))?(?:-(\d+))?", l)
    if not m: return l
    kind, fac, fee = m.groups()
    if kind == "UniV4": return "Uniswap V4"
    if kind == "UniV3": return "Uniswap V3"
    if kind == "UniV2": return "Uniswap V2"
    if kind.startswith("Aerodrome"): return "Aerodrome"
    if kind == "AeroCL": return "Aerodrome Slipstream"
    if fac in KNOWN_FACTORY: return KNOWN_FACTORY[fac]
    if kind == "V2fork": return KNOWN_FACTORY.get(fac, "Uniswap V2-style")
    return f"other V3-style pool ({fac}…)" if fac else "a V3-style pool"

LIVE = os.environ.get("LIVE") == "1"          # same switch the engine uses; the sender writes live_state.json when it is really armed
def _live_state():
    try:
        st = json.load(open(os.path.join(DATA, "live_state.json")))
        return st if time.time() - st.get("t", 0) < 90 else None
    except Exception: return None

_cache = {}; _lock = threading.Lock()
def _rows(path):
    """CSV -> list of dicts, re-parsed only when the file changed (checked at most every 2 s)."""
    now = time.time(); c = _cache.get(path)
    if c and now - c[0] < 2: return c[3]
    try: st = os.stat(path)
    except OSError: return []
    if c and c[1] == st.st_size and c[2] == st.st_mtime: _cache[path] = (now, c[1], c[2], c[3]); return c[3]
    with open(path, newline="", errors="replace") as f: rows = list(csv.DictReader(f))
    _cache[path] = (now, st.st_size, st.st_mtime, rows); return rows

def _f(x, d=0.0):
    try: return float(x)
    except Exception: return d
def _utc_iso(s): return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
def _liq_time(s): return datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=ATH)     # liquidation CSVs are written in box-local (Athens) time
def _day_start_utc():
    n = datetime.now(ATH); return n.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
def _age(path):
    try: return time.time() - os.stat(path).st_mtime
    except OSError: return 1e9
def _control():
    try: return json.load(open(os.path.join(DATA, "control.json")))
    except Exception: return {}

def _route_words(cycle):
    toks, _, pools = cycle.partition(" | ")
    return toks.replace(" > ", " → "), [pool_name(p) for p in pools.split(" , ")] if pools else []

# ------------------------------------------------------------------ arbitrage
def _arb_trades():
    """One trade per block: the best simulated trade that actually ran (only one trade per block can land)."""
    best = {}
    for r in _rows(os.path.join(DATA, "sims.csv")):
        if r.get("sim_ok") != "1": continue
        b = r["decision_block"]
        if b not in best or _f(r["net_usd"]) > _f(best[b]["net_usd"]): best[b] = r
    out = []
    for b, r in best.items():
        path, pools = _route_words(r["cycle"])
        out.append(dict(t=_utc_iso(r["ts_utc"]).timestamp(), block=int(b), route=path, via=" + ".join(dict.fromkeys(pools)), steps=int(r["steps"] or 0),
                        size=_f(r["loan_usd"]), net=_f(r["net_usd"]), gas=_f(r["tx_cost_usd"]), gas_units=int(_f(r["gas_used"])),
                        late=_f(r["plus1_net_usd"]), outcome="profit" if r["result"] == "profit" else "loss", still_there=(r.get("plus1_ok") == "1"), tx=None))
    out.sort(key=lambda x: x["t"]); return out

def _arb_summary():
    rows = _rows(os.path.join(DATA, "sims.csv")); trades = _arb_trades(); d0 = _day_start_utc().timestamp()
    wins = sum(r["result"] == "profit" for r in rows); losses = sum(r["result"] == "loss" for r in rows); reverts = sum(r.get("sim_ok") != "1" for r in rows)
    today = [t for t in trades if t["t"] >= d0]
    pnl_today = sum(t["net"] for t in today); pnl_total = sum(t["net"] for t in trades)
    n = len(rows)
    return dict(trades=trades, attempts=n, wins=wins, losses=losses, reverts=reverts, win_rate=(wins / n if n else 0),
                pnl_total=pnl_total, pnl_today=pnl_today, late_total=sum(t["late"] for t in trades), late_today=sum(t["late"] for t in today),
                gas_total=sum(t["gas"] for t in trades), gas_today=sum(t["gas"] for t in today),
                loss_used=max(0.0, -pnl_today), first_t=(_utc_iso(rows[0]["ts_utc"]).timestamp() if rows else None),
                running=_age(os.path.join(DATA, "engine.log")) < 150)

# ------------------------------------------------------------------ liquidations
def _liq_status():
    try: return json.load(open(os.path.join(LIQ, "status.json")))
    except Exception: return {}
def _liq_trades():
    out = []
    for r in _rows(os.path.join(LIQ, "opportunities.csv")):
        if r.get("sim_ok") != "True": continue
        out.append(dict(t=_liq_time(r["time"]).timestamp(), block=int(_f(r["block"])), route=f'{r["proto"].title()} liquidation: {r["debt_token"]} debt, {r["coll_token"]} collateral',
                        via=r["route"], steps=1, size=_f(r["debt_usd"]), net=_f(r["net_usd"]), gas=_f(r["base_cost_usd"]) + _f(r["prio_usd"]), gas_units=int(_f(r["gas"])),
                        late=0.0, outcome="profit" if _f(r["net_usd"]) > 0 else "loss", still_there=True, tx=None))
    out.sort(key=lambda x: x["t"]); return out
def _liq_summary():
    rows = _rows(os.path.join(LIQ, "opportunities.csv")); trades = _liq_trades(); d0 = _day_start_utc().timestamp(); st = _liq_status()
    today = [t for t in trades if t["t"] >= d0]; n = len(rows)
    wins = sum(t["outcome"] == "profit" for t in trades); reverts = sum(r.get("sim_ok") != "True" for r in rows)
    pnl_total = sum(t["net"] for t in trades); pnl_today = sum(t["net"] for t in today)
    return dict(trades=trades, attempts=n, wins=wins, losses=len(trades) - wins, reverts=reverts, win_rate=(wins / n if n else 0),
                pnl_total=pnl_total, pnl_today=pnl_today, late_total=0.0, late_today=0.0, gas_total=sum(t["gas"] for t in trades), gas_today=sum(t["gas"] for t in today),
                loss_used=max(_f(st.get("guard_booked_usd")), max(0.0, -pnl_today)), first_t=(_liq_time(rows[0]["time"]).timestamp() if rows else None),
                running=_age(os.path.join(LIQ, "liq.log")) < 150, extra=dict(
                    positions=st.get("tracked_positions"), watchlist=st.get("watchlist"), uptime_min=st.get("uptime_min"),
                    lowest_hf=(st.get("lowest_hf") or [[None, None, None]])[0][1:], skipped=sum(v for k, v in st.items() if k.startswith("skip:")),
                    actual=len(_rows(os.path.join(LIQ, "actual_liquidations.csv")))))

# ------------------------------------------------------------------ charts
def _series(trades, key, bucket=300):
    if not trades: return []
    t0 = int(trades[0]["t"] // bucket * bucket); tn = int(time.time() // bucket * bucket)
    agg = collections.defaultdict(float)
    for t in trades: agg[int(t["t"] // bucket * bucket)] += t[key]
    pts, cum = [], 0.0
    for b in range(t0, tn + bucket, bucket):
        cum += agg.get(b, 0.0); pts.append([b, round(cum, 4)])
    return pts

# ------------------------------------------------------------------ live (real transactions, from engine/live/sender.py)
def _live_trades(k):
    out = []
    for r in _rows(os.path.join(DATA, "live_trades.csv")):
        if r["strategy"] != k or r["kind"] != "trade" or r["status"] not in ("success", "reverted", "dropped"): continue
        rw, pl = _route_words(r["label"]) if " | " in r["label"] else (r["label"], [])
        out.append(dict(t=_utc_iso(r["ts_utc"]).timestamp(), block=int(_f(r["block"])), route=rw,
                        via=(" + ".join(dict.fromkeys(pl)) + " · " if pl else "") + ("LIVE · landed" if r["status"] == "success" else "LIVE · " + r["status"]),
                        steps=0, size=_f(r["size_usd"]), net=_f(r["net_usd"]), gas=_f(r["fee_usd"]), gas_units=int(_f(r["gas_used"])), late=0.0,
                        outcome=("profit" if _f(r["net_usd"]) > 0 else ("revert" if r["status"] != "success" else "loss")), still_there=True, tx=r["tx"], live=True,
                        profit=_f(r["profit_usd"])))
    out.sort(key=lambda x: x["t"]); return out
def _live_summary(k, prac):
    tr = _live_trades(k); d0 = _day_start_utc().timestamp(); today = [t for t in tr if t["t"] >= d0]; ls = _live_state() or {}
    n = len(tr); wins = sum(t["outcome"] == "profit" for t in tr); reverts = sum(t["outcome"] == "revert" for t in tr)
    sk = ls.get("strategies", {}).get(k, {})
    pnl_today = sum(t["net"] for t in today)
    s = dict(prac); s.update(trades=tr, attempts=n, wins=wins, losses=n - wins - reverts, reverts=reverts, win_rate=(wins / n if n else 0),
                             pnl_total=sum(t["net"] for t in tr), pnl_today=pnl_today, gas_total=sum(t["gas"] for t in tr), gas_today=sum(t["gas"] for t in today),
                             late_total=0.0, late_today=0.0, loss_used=_f(sk.get("loss_used"), max(0.0, -pnl_today)), gate=sk.get("gate", ""),
                             practice=dict(pnl_total=prac["pnl_total"], attempts=prac["attempts"], wins=prac["wins"]))
    return s

STRAT = {"arbitrage": ("ARBITRAGE", _arb_summary), "liquidations": ("LIQUIDATIONS", _liq_summary)}
def state():
    ctrl = _control(); out = {}; ls = _live_state(); armed = LIVE and bool(ls and ls.get("ready"))
    for k, (title, fn) in STRAT.items():
        s = fn()
        if armed and k in (ls.get("strategies") or {}): s = _live_summary(k, s)
        g = s.get("gate", "") if armed else ""
        paused = bool(ctrl.get(k, {}).get("paused")) or any(w in g for w in ("paused", "limit", "wallet below", "breaker"))
        s["series"] = _series(s["trades"], "net"); s["series_late"] = _series(s["trades"], "late") if k == "arbitrage" else []
        for x in ("trades",): s.pop(x)
        s.update(title=title, mode="LIVE" if armed and k in (ls.get("strategies") or {}) else "PRACTICE", paused=paused, pause_reason=g if paused else "", loss_limit=LOSS_LIMIT[k],
                 status=("PAUSED" if paused else ("RUNNING" if s["running"] else "STOPPED")))
        out[k] = s
    return dict(now=time.time(), strategies=out, control=dict(enabled=os.environ.get("KILLSWITCH_ENABLED") == "1", flags=ctrl),
                wallet=dict(address=WALLET, link=f"https://basescan.org/address/{WALLET}"), live=armed,
                livestate=(dict(floor_eth=ls.get("floor_eth"), floor_hit=ls.get("floor_hit"), receiver=ls.get("receiver"), contracts=ls.get("contracts"),
                                inflight=ls.get("inflight")) if armed else (dict(why_not=(ls or {}).get("why_not") or "engine starting / not armed") if LIVE else None)))

def trades(strategy, limit=200):
    prac = (_arb_trades() if strategy == "arbitrage" else _liq_trades())
    live = _live_trades(strategy) if LIVE else []
    return (list(reversed(live)) + list(reversed(prac)))[:limit]

# ------------------------------------------------------------------ plain-English feed
def _hhmm(ts): return datetime.fromtimestamp(ts, ATH).strftime("%H:%M:%S")
SKIP_WORDS = {"bonus-too-small": "the reward is too small to cover gas", "no-cash-to-redeem": "the lending pool has no cash to pay out the collateral",
              "repay-zero": "nothing to repay"}
def _skip_reason(r):
    s = r.split(":")[-1] if ":" in r else r
    return SKIP_WORDS.get(s, s.replace("-", " "))
def feed(limit=80):
    ev = []
    for r in _rows(os.path.join(DATA, "sims.csv"))[-300:]:
        t = _utc_iso(r["ts_utc"]).timestamp(); path, pools = _route_words(r["cycle"]); loan = _f(r["loan_usd"]); via = " → ".join(dict.fromkeys(pools)) or "pools"
        steps = f'{r["steps"]}-step'
        if r.get("sim_ok") == "1":
            pr = _f(r["sim_profit_usd"]); gas = _f(r["tx_cost_usd"]); net = _f(r["net_usd"]); gap = pr / loan * 100 if loan else 0
            tail = ("one block later it was already gone" if r.get("plus1_ok") != "1" else "it was still there one block later")
            if r["result"] == "profit": ev.append((t, "ok", "ARBITRAGE", f'Found a {gap:.2f}% gap on {path} ({steps}, {via}). {"Test simulation" if LIVE else "Practice trade"} of ${loan:,.0f}: gross ${pr:.4f}, gas ${gas:.4f}, profit ${net:.4f}. {"Handed to the live sender for its own check" if LIVE else "Practice only"}; {tail}.'))
            else: ev.append((t, "skip", "ARBITRAGE", f'Saw a gap on {path} ({via}). Simulated gross ${pr:.4f} was below gas ${gas:.4f}, so net ${net:.4f}. Skipped.'))
        else:
            ev.append((t, "skip", "ARBITRAGE", f'Spotted a possible ${_f(r["local_net_usd"]):.4f} gain on {path} ({via}), but the exact test on the real chain failed: the gap had closed. Cancelled, nothing sent.'))
    for r in _rows(os.path.join(LIQ, "opportunities.csv"))[-120:]:
        t = _liq_time(r["time"]).timestamp(); who = r["borrower"][:6] + "…" + r["borrower"][-4:]
        if r.get("sim_ok") == "True": ev.append((t, "ok", "LIQUIDATIONS", f'{r["proto"].title()} loan {who} was under water (health {_f(r["hf"]):.3f}, debt ${_f(r["debt_usd"]):,.0f}). Practice liquidation: reward ${_f(r["est_bonus_usd"]):.2f}, net ${_f(r["net_usd"]):.4f}.'))
        else:
            why = r["sim_err"].replace("revert:", "").strip()
            why = "the loan turned out to still be healthy" if "healthy" in why else why
            ev.append((t, "skip", "LIQUIDATIONS", f'{r["proto"].title()} loan {who} looked close to the limit (health {_f(r["hf"]):.3f}, debt ${_f(r["debt_usd"]):,.0f}). Exact test on the real chain: {why}. Skipped.'))
    for r in _rows(os.path.join(LIQ, "skipped.csv"))[-60:]:
        t = _liq_time(r["time"]).timestamp(); who = r["borrower"][:6] + "…" + r["borrower"][-4:]
        ev.append((t, "skip", "LIQUIDATIONS", f'{r["proto"].title()} loan {who} (health {_f(r["hf"]):.2f}, debt ${_f(r["debt_usd"]):,.0f}) could not be liquidated: {_skip_reason(r["reason"])}. Skipped.'))
    if LIVE:
        for r in _rows(os.path.join(DATA, "live_trades.csv"))[-200:]:
            t = _utc_iso(r["ts_utc"]).timestamp(); who = r["strategy"].upper(); lab = _route_words(r["label"])[0] if " | " in r["label"] else r["label"]
            if r["kind"] == "sweep":
                if r["status"] == "success": ev.append((t, "ok", who, f"Swept profits ({lab}) to Kenzo's Tangem wallet. Gas ${_f(r['fee_usd']):.4f}."))
                continue
            if r["status"] == "sent": ev.append((t, "ok", who, f"LIVE: real transaction sent for {lab}. Simulated profit ${_f(r['sim_profit_usd']):.4f} after the exact pre-send test."))
            elif r["status"] == "success": ev.append((t, "ok", who, f"LIVE: landed on-chain. Profit ${_f(r['profit_usd']):.4f}, gas ${_f(r['fee_usd']):.4f}, net ${_f(r['net_usd']):.4f}."))
            elif r["status"] == "reverted": ev.append((t, "skip", who, f"LIVE: another bot got there first, so the trade cancelled itself. Only gas was lost: ${_f(r['fee_usd']):.4f}."))
            else: ev.append((t, "skip", who, f"LIVE: transaction was not mined ({lab})."))
        try:
            with open(os.path.join(DATA, "live_skips.csv"), errors="replace") as f: lines = collections.deque(f, 40)
            for ln in lines:
                p = ln.rstrip("\n").split(",", 3)
                if len(p) == 4:
                    lab = p[2].split(" | ")[0].replace(" > ", " → ")
                    ev.append((_f(p[0]), "skip", p[1].upper(), f"LIVE safety check said no to {lab}: {p[3]}. Nothing sent."))
        except OSError: pass
    ev.sort(key=lambda e: -e[0])
    return [dict(t=e[0], hhmm=_hhmm(e[0]), kind=e[1], who=e[2], text=e[3]) for e in ev[:limit]]
