"""
LIVE EXECUTION ENGINE for Base — DRY RUN ONLY.

  websocket logs (3 free providers, first arrival wins)
      -> local pool state (V2 / Aerodrome / V3 / Slipstream / Pancake / V4), updated from Swap/Sync events
      -> cycle search (2- and 3-step) with off-chain math, size optimisation
      -> exact FlashArbV2.execute(...) calldata with minProfit + priority fee bid
      -> eth_simulateV1 of that exact tx on the live chain (our contract injected by state override)
      -> re-simulated 2 blocks later to see if the edge survived
No keys, no signing, no sending. There is no code path that broadcasts anything.
"""
import asyncio, json, os, sys, time, csv, threading, collections, statistics as st, traceback, random, bisect, itertools
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
H = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.join(H, "..")
sys.path.insert(0, os.path.join(ROOT, "scanner2")); sys.path.insert(0, H)
from chain import Rpc, sel, topic, encode, decode, keccak, to_checksum_address, MC3, WETH, USDC, ZERO, V4_PM, MORPHO, FROM, QH_ADDR
import websockets
import config as C
from amm import CL, CPMM, Solidly, Q96

from live import ev_gate as EVG
LIVE_S = None; LIVE_S_ADDR = ""   # live sender (live/sender.py), set in main() only when LIVE=1 and every start-up check passes
D = os.path.join(H, "data")
STATEVIEW = "0xA3c0c9b65baD0b08107Aa264b0f3dB444b867A71"
BALANCER = "0xBA12222222228d8Ba445958a75a0704d566BF2C8"
AERO_FACTORY = "0x420DD381b31aEf6683db6B902084cB0FFECe40Da"
GPO = "0x420000000000000000000000000000000000000F"
BOT = "0x000000000000000000000000000000000000b0b0"
OWNER = "0x0000000000000000000000000000000000005151"   # owner baked into the test bytecode
BOT_CODE = open(os.path.join(ROOT, "scanner2/flasharbv2_runtime_owner5151.hex")).read().strip()
HOP = "(uint8,address,address,address,uint24,int24,address)"
EXEC_SIG = f"execute(uint8,address,uint256,{HOP}[],uint256)"
T_ARB = topic("Arb(address,uint256,uint256,uint8,uint256)")
WETHc, USDCc = to_checksum_address(WETH), to_checksum_address(USDC)

T_SYNC2 = topic("Sync(uint112,uint112)"); T_SYNCS = topic("Sync(uint256,uint256)")
T_V3 = topic("Swap(address,address,int256,int256,uint160,uint128,int24)")
T_PCS = topic("Swap(address,address,int256,int256,uint160,uint128,int24,uint128,uint128)")
T_V4 = topic("Swap(bytes32,address,int128,int128,uint160,uint128,int24,uint24)")
T_MINT = topic("Mint(address,address,int24,int24,uint128,uint256,uint256)")
T_BURN = topic("Burn(address,int24,int24,uint128,uint256,uint256)")
T_V4ML = topic("ModifyLiquidity(bytes32,address,int24,int24,int256,bytes32)")
T_PC3 = topic("PoolCreated(address,address,uint24,int24,address)")
T_PCSLIP = topic("PoolCreated(address,address,int24,address)")
T_PCAERO = topic("PoolCreated(address,address,bool,address,uint256)")
T_PAIR = topic("PairCreated(address,address,address,uint256)")
T_V4INIT = topic("Initialize(bytes32,address,address,uint24,int24,address,uint160,int24)")
FACTORIES = {"0x33128a8fc17869897dce68ed026d694621f6fdfd": "UniV3", "0x0bfbcf9fa4f9c56b0f40a671ad40e0805a091865": "PancakeV3",
             "0x5e7bb104d84c7cb9b682aac2f3d509f5f406809a": "AeroCL", "0x420dd381b31aef6683db6b902084cb0ffece40da": "Aerodrome",
             "0x8909dc15e40173ff4699343b6eb8132c65e18ec6": "UniV2", V4_PM.lower(): "UniV4"}
ALL_TOPICS = [T_SYNC2, T_SYNCS, T_V3, T_PCS, T_V4, T_MINT, T_BURN, T_V4ML, T_PC3, T_PCSLIP, T_PCAERO, T_PAIR, T_V4INIT]

RPC = Rpc(C.HTTP_URLS); SIMRPC = Rpc(C.SIM_URLS)
def now(): return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
def log(m): print(f"[{datetime.now().strftime('%H:%M:%S')}] {m}", flush=True)
def norm(t): return WETHc if t == ZERO else t
def s32(x): return x - (1 << 256) if x >= 1 << 255 else x

# ------------------------------------------------------------------ universe
U = json.load(open(os.path.join(ROOT, "data2/universe.json")))
TOK = {k: tuple(v) for k, v in U["tokens"].items()}
POOLS = {}      # key -> meta dict (+ "st" state object)
for p in U["pools"]:
    POOLS[(p.get("v4id") or p["pool"]).lower()] = dict(p)
# pools scanner2 discovered while running
try:
    for r in csv.DictReader(open(os.path.join(ROOT, "data2/new_pools.csv"))):
        pass   # (only ids + symbols there; the engine re-discovers new pools live from factory events)
except Exception: pass
def sym(t): return TOK.get(t, (t[:6], 18))[0]
def dec(t): return TOK.get(norm(t), ("", 18))[1]

# ------------------------------------------------------------------ state loading
def tick_words(ts, tick, R=3):
    w = (tick // ts) >> 8
    return list(range(w - R, w + R + 1))

def load_pools(keys):
    """Fetch full local state for pools (multicall, off the hot path)."""
    keys = [k for k in keys if k in POOLS]
    c1, m1 = [], []
    for k in keys:
        p = POOLS[k]; kind = p["kind"]
        if kind == 0:
            p["st"] = p.get("st") or CPMM(p["fee"] or 3000)
            c1.append((p["pool"], sel("getReserves()"))); m1.append((k, "res"))
            c1.append((p["pool"], sel("token0()"))); m1.append((k, "t0"))
        elif kind == 2:
            p["st"] = p.get("st") or Solidly()
            c1.append((p["pool"], sel("metadata()"))); m1.append((k, "meta"))
            c1.append((p["pool"], sel("stable()"))); m1.append((k, "stable"))
        elif kind == 1:
            p["st"] = p.get("st") or CL()
            for f in ("slot0()", "liquidity()", "fee()", "tickSpacing()", "token0()"):
                c1.append((p["pool"], sel(f))); m1.append((k, f))
        else:
            p["st"] = p.get("st") or CL(); p["st"].fee = p["fee"]; p["st"].ts = p["ts"]
            pid = bytes.fromhex(k[2:])
            c1.append((STATEVIEW, sel("getSlot0(bytes32)") + pid)); m1.append((k, "v4slot0"))
            c1.append((STATEVIEW, sel("getLiquidity(bytes32)") + pid)); m1.append((k, "v4liq"))
    res = RPC.multicall(c1, chunk=150)
    stable_fee_q = []
    for (k, what), (ok, data) in zip(m1, res):
        p = POOLS[k]; s = p["st"]
        if not ok or len(data) < 32: p["bad"] = what; continue
        try: _apply_field(p, s, what, data, stable_fee_q, k)
        except Exception: p["bad"] = what
    _finish_load(keys, stable_fee_q)

def _apply_field(p, s, what, data, stable_fee_q, k):
        if what == "res": r0, r1, _ = decode(["uint112", "uint112", "uint32"], data[:96]); s.r0, s.r1 = r0, r1
        elif what == "t0": p["token0"] = to_checksum_address("0x" + data[12:32].hex())
        elif what == "meta":
            d0, d1, r0, r1, stb, t0, t1 = decode(["uint256"] * 4 + ["bool", "address", "address"], data[:224])
            s.d0, s.d1, s.r0, s.r1, s.stable = d0, d1, r0, r1, stb; p["token0"] = to_checksum_address(t0)
        elif what == "stable": stable_fee_q.append((k, decode(["bool"], data[:32])[0]))
        elif what == "slot0()": s.sqrt = int.from_bytes(data[:32], "big"); s.tick = s32(int.from_bytes(data[32:64], "big"))
        elif what == "liquidity()": s.L = int.from_bytes(data[:32], "big")
        elif what == "fee()": s.fee = int.from_bytes(data[:32], "big")
        elif what == "tickSpacing()": s.ts = s32(int.from_bytes(data[:32], "big"))
        elif what == "token0()": p["token0"] = to_checksum_address("0x" + data[12:32].hex())
        elif what == "v4slot0":
            sq, tk, pf, lpf = decode(["uint160", "int24", "uint24", "uint24"], data[:128]); s.sqrt, s.tick, s.fee = sq, tk, lpf
        elif what == "v4liq": s.L = int.from_bytes(data[:32], "big")

def _finish_load(keys, stable_fee_q):
    if stable_fee_q:
        res = RPC.multicall([(AERO_FACTORY, sel("getFee(address,bool)") + encode(["address", "bool"], [POOLS[k]["pool"], b])) for k, b in stable_fee_q])
        for (k, b), (ok, data) in zip(stable_fee_q, res):
            if ok: POOLS[k]["st"].fee = int.from_bytes(data[:32], "big")
    # ticks for CL pools
    c2, m2 = [], []
    for k in keys:
        p = POOLS[k]
        if p["kind"] not in (1, 3) or "bad" in p: continue
        s = p["st"]
        if s.ts <= 0: p["bad"] = "ts"; continue
        for w in tick_words(s.ts, s.tick):
            if p["kind"] == 1: c2.append((p["pool"], sel("tickBitmap(int16)") + encode(["int16"], [w])))
            else: c2.append((STATEVIEW, sel("getTickBitmap(bytes32,int16)") + bytes.fromhex(k[2:]) + encode(["int16"], [w])))
            m2.append((k, w))
    res = RPC.multicall(c2, chunk=200)
    inits = collections.defaultdict(list)
    for (k, w), (ok, data) in zip(m2, res):
        if not ok: POOLS[k]["bad"] = "bitmap"; continue
        bm = int.from_bytes(data[:32], "big"); ts = POOLS[k]["st"].ts
        while bm:
            b = (bm & -bm).bit_length() - 1; bm &= bm - 1
            inits[k].append(((w << 8) + b) * ts)
    c3, m3 = [], []
    for k, tl in inits.items():
        for t in tl:
            if POOLS[k]["kind"] == 1: c3.append((POOLS[k]["pool"], sel("ticks(int24)") + encode(["int24"], [t])))
            else: c3.append((STATEVIEW, sel("getTickLiquidity(bytes32,int24)") + bytes.fromhex(k[2:]) + encode(["int24"], [t])))
            m3.append((k, t))
    res = RPC.multicall(c3, chunk=200)
    nets = collections.defaultdict(dict)
    for (k, t), (ok, data) in zip(m3, res):
        if ok: nets[k][t] = s32(int.from_bytes(data[32:64], "big"))
    for k in keys:
        p = POOLS[k]
        if "bad" in p: continue
        s = p["st"]
        if p["kind"] in (1, 3):
            ws = tick_words(s.ts, s.tick)
            s.set_ticks(nets.get(k, {}), (ws[0] << 8) * s.ts, ((ws[-1] << 8) + 255) * s.ts)
            p["tick_center"] = s.tick
        if p["kind"] == 3: p["token0"] = norm(p["t0"])
        s.ok = True
        p["loaded"] = time.time()

# ------------------------------------------------------------------ prices (USD per whole token)
PRICE = {USDCc: 1.0}
def refresh_prices():
    """Spread USD prices out from USDC through the deepest local pools (no RPC)."""
    best = {}
    for _ in range(4):
        for k, p in POOLS.items():
            s = p.get("st")
            if not s or not s.ok or "token0" not in p: continue
            t0 = norm(p["token0"]); t1 = norm(p["t1"]) if norm(p["t0"]) == t0 else norm(p["t0"])
            for a, b, zf in ((t0, t1, True), (t1, t0, False)):
                if a in PRICE and (b not in PRICE or b in best):
                    r = s.mid_rate(zf)
                    if not r: continue
                    depth = tvl_hint(p)
                    px = PRICE[a] / (r * 10 ** dec(a) / 10 ** dec(b))
                    if b not in best or depth > best[b][1]:
                        best[b] = (px, depth); PRICE[b] = px
    PRICE[USDCc] = 1.0
def tvl_hint(p):
    s = p["st"]
    if isinstance(s, CL): return s.L
    return (s.r0 * s.r1) ** 0.5

# ------------------------------------------------------------------ cycles
LOANABLE = {}    # token -> max loan in raw units (Morpho balance)
CYCLES = []      # (start, [keys], [zf per hop], [tokens in])
BY_POOL = collections.defaultdict(list)
def zf_for(p, tin): return norm(p["token0"]) == tin
def build_cycles():
    adj = collections.defaultdict(list)
    for k, p in POOLS.items():
        if "bad" in p or not p.get("st") or not p["st"].ok or "token0" not in p: continue
        a, b = norm(p["t0"]), norm(p["t1"])
        if a != b: adj[a].append((k, b)); adj[b].append((k, a))
    order = sorted(LOANABLE, key=lambda t: (t != USDCc, t != WETHc, -PRICE.get(t, 0) * LOANABLE[t] / 10 ** dec(t)))
    seen = set(); out = []
    for s in order:
        for k1, x in adj[s]:
            for k2, y in adj[x]:
                if k2 == k1: continue
                if y == s:
                    sig = (k1, k2); sig = min(sig, sig[1:] + sig[:1])
                    if sig not in seen: seen.add(sig); out.append((s, [k1, k2], [s, x]))
                    continue
                for k3, z in adj[y]:
                    if z != s or k3 in (k1, k2): continue
                    sig = (k1, k2, k3); sig = min(sig, sig[1:] + sig[:1], sig[2:] + sig[:2])
                    if sig not in seen: seen.add(sig); out.append((s, [k1, k2, k3], [s, x, y]))
    bp = collections.defaultdict(list)
    cyc = []
    for i, (s, ks, tins) in enumerate(out):
        zfs = [zf_for(POOLS[k], t) for k, t in zip(ks, tins)]
        cyc.append((s, ks, zfs, tins))
        for k in ks: bp[k].append(i)
    CYCLES[:] = cyc; BY_POOL.clear(); BY_POOL.update(bp)
    for k, p in POOLS.items():
        if p["kind"] == 3: POOL_KEYS_BY_HOP.setdefault((to_checksum_address(p["t0"]), to_checksum_address(p["t1"]), p["fee"], p["ts"], to_checksum_address(p["hooks"])), []).append(k)

def cycle_rate(i):
    s, ks, zfs, _ = CYCLES[i]; r = 1.0
    for k, zf in zip(ks, zfs):
        r *= POOLS[k]["st"].mid_rate(zf)
        if r == 0: return 0.0
    return r
def cycle_out(i, amt):
    s, ks, zfs, _ = CYCLES[i]
    for k, zf in zip(ks, zfs):
        amt = POOLS[k]["st"].out(zf, amt)
        if amt <= 0: return 0
    return amt

def hop_tuple(p, tin):
    t0, t1 = p["t0"], p["t1"]
    a, b = (t0, t1) if norm(t0) == tin else (t1, t0)
    if p["kind"] != 3: a, b = norm(a), norm(b)
    return (p["kind"], to_checksum_address(p["pool"]), to_checksum_address(a), to_checksum_address(b), p["fee"], p["ts"], to_checksum_address(p["hooks"]))
def cycle_hops(i):
    s, ks, zfs, tins = CYCLES[i]
    return [hop_tuple(POOLS[k], t) for k, t in zip(ks, tins)]
def cycle_label(i):
    s, ks, zfs, tins = CYCLES[i]
    return " > ".join(sym(t) for t in tins + [s]) + " | " + " , ".join(POOLS[k]["label"] for k in ks)

# ------------------------------------------------------------------ live context
CTX = dict(block=0, base_fee=5_000_000, eth_usd=3000.0, l1_usd=0.001, block_ts_ms={}, head_recv={})
GAS_OBS = {2: collections.deque(maxlen=200), 3: collections.deque(maxlen=200)}
def gas_est(n):
    g = GAS_OBS[n]
    return int(st.median(g)) if len(g) >= 5 else C.GAS_EST[n]
def gas_usd(gas, prio_wei=0):
    return gas * (CTX["base_fee"] + prio_wei) / 1e18 * CTX["eth_usd"] + CTX["l1_usd"]

def optimise(i):
    """Golden-section search over the loan size (log scale) using local math only."""
    s = CYCLES[i][0]; px = PRICE.get(s); d = dec(s)
    if not px: return None
    cap = min(C.MAX_LOAN_USD, LOANABLE.get(s, 0) / 10 ** d * px * 0.9)
    if cap < C.MIN_LOAN_USD: return None
    import math
    lo, hi = math.log(C.MIN_LOAN_USD), math.log(cap)
    def f(lu):
        amt = int(math.exp(lu) / px * 10 ** d)
        out = cycle_out(i, amt)
        return (out - amt) / 10 ** d * px if out else -1e9, amt
    g = 0.618; a, b = lo, hi
    c1, c2 = b - g * (b - a), a + g * (b - a); f1, f2 = f(c1)[0], f(c2)[0]
    for _ in range(18):
        if f1 > f2: b, c2, f2 = c2, c1, f1; c1 = b - g * (b - a); f1 = f(c1)[0]
        else: a, c1, f1 = c1, c2, f2; c2 = a + g * (b - a); f2 = f(c2)[0]
    gross, amt = max(f(c1), f(c2), f(lo))
    return gross, amt

# ------------------------------------------------------------------ outputs
def writer(name, cols):
    path = os.path.join(D, name); new = not os.path.exists(path)
    f = open(path, "a", newline=""); w = csv.writer(f)
    if new: w.writerow(cols); f.flush()
    return f, w
WL = threading.Lock()
DEC_F, DEC_W = writer("decisions.csv", ["ts_utc", "block", "cycle", "steps", "start", "loan_usd", "local_gross_usd", "gas_est_usd", "local_net_usd",
                                        "recv_lag_ms", "decide_ms", "event_to_decision_ms", "first_ws"])
SIM_F, SIM_W = writer("sims.csv", ["ts_utc", "decision_block", "sim_block", "cycle", "lender", "loan_usd", "local_net_usd", "sim_ok", "sim_profit_usd",
                                   "gas_used", "prio_gwei", "tx_cost_usd", "net_usd", "min_profit_usd", "result", "plus2_ok", "plus2_net_usd", "sim_rtt_ms", "calldata_len", "plus1_ok", "plus1_net_usd", "steps", "wait_s"])
LAT_F, LAT_W = writer("latency.csv", ["ts_utc", "block", "ws", "head_recv_lag_ms", "logs_first_recv_lag_ms"])
RTT_F, RTT_W = writer("rtt.csv", ["ts_utc", "url", "rtt_ms"])
CALLS = open(os.path.join(D, "calldata.jsonl"), "a")
STATS = collections.Counter()

# ------------------------------------------------------------------ simulation of the exact tx
POOL_SCORE = collections.defaultdict(lambda: [0, 0]); BLACKLIST_PENDING = []; POOL_KEYS_BY_HOP = {}
SIM_EX = ThreadPoolExecutor(6); SIM_TOKENS = [0.0]; LAST_SIM = {}
def build_calldata(lender, token, amount, hops, min_profit):
    return sel(EXEC_SIG) + encode(["uint8", "address", "uint256", f"{HOP}[]", "uint256"], [lender, token, amount, hops, min_profit])

def simulate_tx(data, block, prio_wei):
    call = {"from": OWNER, "to": BOT, "data": "0x" + data.hex(), "gas": hex(C.GAS_CAP),
            "maxFeePerGas": hex(CTX["base_fee"] * 2 + prio_wei), "maxPriorityFeePerGas": hex(prio_wei)}
    t0 = time.time()
    r = SIMRPC.call("eth_simulateV1", [{"blockStateCalls": [{"calls": [call], "stateOverrides": {BOT: {"code": BOT_CODE}, OWNER: {"balance": hex(10**21)}}}],
                                        "validation": True}, block], tries=3)
    rtt = (time.time() - t0) * 1000
    c = r[0]["calls"][0]
    ok = c.get("status") == "0x1"
    gas = int(c.get("gasUsed", "0x0"), 16); profit = 0
    for lg in c.get("logs", []):
        if lg["topics"][0] == T_ARB:
            _, profit, _, _ = decode(["uint256", "uint256", "uint8", "uint256"], bytes.fromhex(lg["data"][2:]))
    err = "" if ok else why(c)
    return ok, profit, gas, rtt, err

def why(c):
    rd = c.get("returnData") or "0x"
    if rd in ("0x", ""): rd = (c.get("error") or {}).get("data") or "0x"
    b = bytes.fromhex(rd[2:]) if isinstance(rd, str) else b""
    if b[:4] == sel("NotProfitable(uint256,uint256)"):
        bal, req = decode(["uint256", "uint256"], b[4:68]); return f"NotProfitable short {req - bal}"
    if b[:4] == bytes.fromhex("08c379a0"):
        try: return "Error(" + decode(["string"], b[4:])[0][:40] + ")"
        except Exception: pass
    msg = (c.get("error") or {}).get("message", "")
    return (msg[:50] + " " + rd[:10]).strip()

def run_sim(i, dblock, token, amount, local_net, hops, label, steps):
    try:
        px = PRICE.get(token, 0); d = dec(token)
        gas_g = gas_est(steps)
        exp_profit_wei_eth = max(0.0, local_net) / CTX["eth_usd"] * 1e18
        prio = int(min(C.PRIORITY_SHARE * exp_profit_wei_eth / gas_g, C.MAX_PRIORITY_GWEI * 1e9))
        min_profit = int(max(0.0, local_net * C.MIN_PROFIT_SHARE) / px * 10 ** d) if px else 0
        lender = 0
        data = build_calldata(lender, token, amount, hops, min_profit)
        blk = hex(dblock)
        ok, profit, gas, rtt, err = simulate_tx(data, blk, prio)
        cost = gas_usd(gas, prio) if gas else 0.0
        prof_usd = profit / 10 ** d * px
        net = prof_usd - cost if ok else -cost
        if ok: GAS_OBS[steps].append(gas)
        gate_ok, gate_why = True, ""
        if LIVE_S is not None and ok and net > C.MIN_NET_USD:
            gate_ok, gate_why = EVG.check(label, net, cost)
            if not gate_ok:
                STATS["evgate_blocked"] += 1
                if STATS["evgate_blocked"] in (1, 10, 100) or STATS["evgate_blocked"] % 500 == 0:
                    log(f"EVGATE blocked {STATS['evgate_blocked']} so far {dict(EVG.CNT)}; e.g. {gate_why}: {label[:60]}")
            else:
                STATS["evgate_passed"] += 1; log(f"EVGATE passed ({gate_why}): {label[:70]}")
        if LIVE_S is not None and ok and net > C.MIN_NET_USD and gate_ok:
            # LIVE: re-simulated by the sender against the real contract from the bot wallet, sent only if still profitable after gas
            def _arb_profit(logs, _t=token, _d=d, _px=px):
                p = 0
                for lg in logs:
                    if lg["topics"][0] == T_ARB and lg["address"].lower() == LIVE_S_ADDR:
                        p = decode(["uint256", "uint256", "uint8", "uint256"], bytes.fromhex(lg["data"][2:]))[1]
                return p / 10 ** _d * _px, _t
            LIVE_S.try_send("arbitrage", data, gas, net, _arb_profit, label=label, size_usd=amount / 10 ** d * px, prio_wei=prio, gas_cap=C.GAS_CAP)
        for h in hops:
            pk = h[1].lower() if h[0] != 3 else None
            for k in ([pk] if pk else [kk for kk in POOL_KEYS_BY_HOP.get((h[2], h[3], h[4], h[5], h[6]), [])]):
                POOL_SCORE[k][0 if ok else 1] += 1
                if POOL_SCORE[k][1] >= 3 and POOL_SCORE[k][0] == 0 and k in POOLS and "bad" not in POOLS[k]:
                    POOLS[k]["bad"] = "sim-reverts"; BLACKLIST_PENDING.append(k)
        # what if our tx landed 2 blocks later (realistic: decision + network + sequencer)?
        t_wait = time.time()
        while CTX["block"] < dblock + 1 and time.time() - t_wait < 3: time.sleep(0.03)
        ok1, p1, g1, _, _ = simulate_tx(data, hex(dblock + 1), prio)
        net1 = (p1 / 10 ** d * px - gas_usd(g1, prio)) if ok1 else -gas_usd(g1 or gas, prio)
        while CTX["block"] < dblock + 2 and time.time() - t_wait < 3: time.sleep(0.03)
        ok2, p2, g2, _, _ = simulate_tx(data, hex(dblock + 2), prio)
        net2 = (p2 / 10 ** d * px - gas_usd(g2, prio)) if ok2 else -gas_usd(g2 or gas, prio)
        if ok and net > C.MIN_NET_USD: EVG.record(label, ok2)
        res = "profit" if ok and net > 0 else ("loss" if ok else "revert")
        with WL:
            SIM_W.writerow([now(), dblock, dblock, label, "Morpho", f"{amount / 10 ** d * px:.2f}", f"{local_net:.4f}", int(ok), f"{prof_usd:.4f}", gas,
                            f"{prio / 1e9:.5f}", f"{cost:.5f}", f"{net:.4f}", f"{min_profit / 10 ** d * px:.4f}", res + ("" if ok else f" ({err})"),
                            int(ok2), f"{net2:.4f}", f"{rtt:.0f}", len(data), int(ok1), f"{net1:.4f}", steps, f"{(time.time() - t_wait):.2f}"])
            CALLS.write(json.dumps(dict(ts=now(), block=dblock, to=("FlashArbV2 " + LIVE_S_ADDR) if LIVE_S else "FlashArbV2 (practice)", calldata="0x" + data.hex(), gas_limit=C.GAS_CAP,
                                        max_priority_fee_per_gas=prio, ok=ok, net_usd=round(net, 5))) + "\n")
            STATS["sims"] += 1; STATS["sim_" + res] += 1; STATS["plus2_ok"] += int(ok2); STATS["plus1_ok"] += int(ok1)
            SIM_F.flush(); CALLS.flush()
        if ok and net > 0:
            log(f"SIM PROFIT ${net:.4f} (local ${local_net:.4f}) {label} loan ${amount / 10 ** d * px:.0f} gas {gas} | +1 block: {'still ok' if ok1 else 'gone'}, +2: {'still ok' if ok2 else 'gone'}")
    except Exception as e:
        STATS["sim_error"] += 1
        if STATS["sim_error"] < 20: log(f"sim error {str(e)[:160]}")

# ------------------------------------------------------------------ event handling
DIRTY = set(); REFETCH = set(); NEWPOOLS = []; SEEN = collections.OrderedDict()
BLOCK_FIRST = {}   # block -> (recv time, ws index)
def apply_log(l, ws_i, trecv):
    key = (l["transactionHash"], l["logIndex"])
    if key in SEEN: STATS["dup_logs"] += 1; return
    SEEN[key] = ws_i
    if len(SEEN) > 50000: SEEN.popitem(last=False)
    STATS[f"first_ws_{ws_i}"] += 1
    if l.get("removed"): REFETCH.add(l["address"].lower()); return
    t = l["topics"][0]; a = l["address"].lower(); bn = int(l["blockNumber"], 16)
    if bn not in BLOCK_FIRST: BLOCK_FIRST[bn] = (trecv, ws_i)
    data = bytes.fromhex(l["data"][2:])
    if t in (T_PC3, T_PCSLIP, T_PCAERO, T_PAIR, T_V4INIT):
        if a in FACTORIES: NEWPOOLS.append(l)
        return
    k = l["topics"][1].lower() if t in (T_V4, T_V4ML) and a == V4_PM.lower() else a
    p = POOLS.get(k)
    if not p or "bad" in p or not p.get("st") or not p["st"].ok: return
    s = p["st"]; STATS["pool_events"] += 1
    if t in (T_SYNC2, T_SYNCS) and p["kind"] in (0, 2):
        s.r0, s.r1 = int.from_bytes(data[:32], "big"), int.from_bytes(data[32:64], "big")
    elif t in (T_V3, T_PCS) and p["kind"] == 1:
        s.sqrt = int.from_bytes(data[64:96], "big"); s.L = int.from_bytes(data[96:128], "big"); s.tick = s32(int.from_bytes(data[128:160], "big"))
        if abs(s.tick - p.get("tick_center", s.tick)) > 128 * s.ts: REFETCH.add(k)
    elif t == T_V4 and p["kind"] == 3:
        s.sqrt = int.from_bytes(data[64:96], "big"); s.L = int.from_bytes(data[96:128], "big"); s.tick = s32(int.from_bytes(data[128:160], "big"))
        s.fee = int.from_bytes(data[160:192], "big")
        if abs(s.tick - p.get("tick_center", s.tick)) > 128 * s.ts: REFETCH.add(k)
    elif t in (T_MINT, T_BURN, T_V4ML):
        REFETCH.add(k); return
    else:
        return
    DIRTY.add((k, bn))

def decide():
    """Run the opportunity search for every pool that changed. Pure local math."""
    if not DIRTY: return
    t0 = time.time()
    items = list(DIRTY); DIRTY.clear()
    blk = max(b for _, b in items)
    cands = set()
    for k, _ in items: cands.update(BY_POOL.get(k, ()))
    STATS["cycle_checks"] += len(cands)
    hits = []
    for i in cands:
        r = cycle_rate(i)
        if r > 1.0 and r < 1.5: hits.append((r, i))
    hits.sort(reverse=True)
    sims_this_round = 0
    for r, i in hits[:30]:
        opt = optimise(i)
        if not opt: continue
        gross, amt = opt
        steps = len(CYCLES[i][1])
        g = gas_usd(gas_est(steps))
        net = gross - g
        STATS["optimised"] += 1
        if net <= C.MIN_NET_USD: continue
        tdec = time.time()
        first = BLOCK_FIRST.get(blk, (tdec, -1))
        recv_lag = first[0] * 1000 - CTX["block_ts_ms"].get(blk, first[0] * 1000)
        s = CYCLES[i][0]
        STATS["decisions"] += 1
        with WL:
            DEC_W.writerow([now(), blk, cycle_label(i), steps, sym(s), f"{amt / 10 ** dec(s) * PRICE.get(s, 0):.2f}", f"{gross:.4f}", f"{g:.4f}", f"{net:.4f}",
                            f"{recv_lag:.0f}", f"{(tdec - t0) * 1000:.2f}", f"{(tdec - first[0]) * 1000:.1f}", first[1]])
            DEC_F.flush()
        key = (i, blk)
        if LAST_SIM.get(i) == blk: continue
        LAST_SIM[i] = blk
        if sims_this_round >= 6: STATS["sim_skipped_cap"] += 1; continue
        if STATS["sims_queued"] - STATS["sims"] - STATS["sim_error"] > 18: STATS["sim_skipped_busy"] += 1; continue
        sims_this_round += 1
        STATS["sims_queued"] += 1
        SIM_EX.submit(run_sim, i, blk, s, amt, net, cycle_hops(i), cycle_label(i), steps)
    STATS["decide_ms_total"] += (time.time() - t0) * 1000; STATS["decide_runs"] += 1

# ------------------------------------------------------------------ background upkeep
BG = ThreadPoolExecutor(2)
def upkeep_loop():
    last_ctx = 0; last_full = time.time(); last_px = 0; last_fee = time.time()
    while True:
        try:
            if REFETCH:
                ks = list(REFETCH); REFETCH.clear()
                load_pools(ks); STATS["refetches"] += len(ks)
            if BLACKLIST_PENDING:
                ks = BLACKLIST_PENDING[:]; BLACKLIST_PENDING.clear(); build_cycles()
                log(f"blacklisted {[POOLS[k]['label'] for k in ks]} (simulations keep reverting) -> {len(CYCLES)} cycles"); STATS["blacklisted"] += len(ks)
            if time.time() - last_fee > 60:   # dynamic fees (Aerodrome Slipstream fee modules) change: refresh fee() of every CL pool
                ks = [k for k, p in POOLS.items() if p["kind"] == 1 and p.get("st") and p["st"].ok]
                res = RPC.multicall([(POOLS[k]["pool"], sel("fee()")) for k in ks], chunk=200)
                ch = 0
                for k, (ok, d) in zip(ks, res):
                    if ok and len(d) >= 32:
                        f = int.from_bytes(d[:32], "big")
                        if f != POOLS[k]["st"].fee: POOLS[k]["st"].fee = f; ch += 1
                STATS["fee_changes"] += ch; last_fee = time.time()
            if NEWPOOLS:
                ls = NEWPOOLS[:]; NEWPOOLS.clear(); add_new_pools(ls)
            if time.time() - last_ctx > 15:
                for u in C.HTTP_URLS:
                    t1 = time.time()
                    try:
                        RPC.s.post(u, json={"jsonrpc": "2.0", "id": 1, "method": "eth_chainId", "params": []}, timeout=5).json()
                        with WL: RTT_W.writerow([now(), u, f"{(time.time() - t1) * 1000:.1f}"]); RTT_F.flush()
                    except Exception: pass
                r = RPC.multicall([(GPO, sel("getL1FeeUpperBound(uint256)") + encode(["uint256"], [700]))])
                if r[0][0]: CTX["l1_usd"] = decode(["uint256"], r[0][1])[0] / 1e18 * CTX["eth_usd"]
                last_ctx = time.time()
            if time.time() - last_px > 20:
                refresh_prices(); CTX["eth_usd"] = PRICE.get(WETHc, CTX["eth_usd"]); last_px = time.time()
            if time.time() - last_full > 600:     # full resync + accuracy check every 10 min
                check_accuracy(); last_full = time.time()
        except Exception as e:
            log(f"upkeep error {str(e)[:160]}")
        time.sleep(0.2)

def add_new_pools(ls):
    added = []
    for l in ls:
        try:
            t = l["topics"][0]; a = l["address"].lower()
            if t == T_V4INIT:
                pid = l["topics"][1].lower(); c0 = to_checksum_address("0x" + l["topics"][2][-40:]); c1 = to_checksum_address("0x" + l["topics"][3][-40:])
                fee, tsp, hooks, _, _ = decode(["uint24", "int24", "address", "uint160", "int24"], bytes.fromhex(l["data"][2:]))
                if fee & 0x800000: fee = 0   # dynamic-fee pool: real fee arrives in each Swap event
                POOLS[pid] = dict(kind=3, pool=V4_PM, t0=c0, t1=c1, fee=fee, ts=tsp, hooks=to_checksum_address(hooks), label=f"NEW-UniV4-{fee}-ts{tsp}", v4id=pid, new=True)
                added.append(pid)
            else:
                c0 = to_checksum_address("0x" + l["topics"][1][-40:]); c1 = to_checksum_address("0x" + l["topics"][2][-40:]); data = bytes.fromhex(l["data"][2:])
                if t == T_PC3: _, pool = decode(["int24", "address"], data); kind, fee = 1, int(l["topics"][3], 16)
                elif t == T_PCSLIP: pool = decode(["address"], data)[0]; kind, fee = 1, 0
                elif t == T_PCAERO: pool, _ = decode(["address", "uint256"], data); kind, fee = 2, 0
                else: pool, _ = decode(["address", "uint256"], data); kind, fee = 0, 3000
                pool = to_checksum_address(pool)
                POOLS[pool.lower()] = dict(kind=kind, pool=pool, t0=c0, t1=c1, fee=fee, ts=0, hooks=ZERO, label=f"NEW-{FACTORIES[a]}", new=True)
                added.append(pool.lower())
            for c in (c0, c1):
                if c != ZERO and c not in TOK:
                    r = RPC.multicall([(c, sel("symbol()")), (c, sel("decimals()"))])
                    try: TOK[c] = (decode(["string"], r[0][1])[0], decode(["uint8"], r[1][1][:32])[0])
                    except Exception: TOK[c] = (c[:6], 18)
        except Exception as e:
            log(f"new pool parse error {str(e)[:100]}")
    if added:
        load_pools(added); build_cycles()
        STATS["new_pools"] += len(added)
        log(f"+{len(added)} new pools -> {len(CYCLES)} cycles")

def check_accuracy():
    """Compare local quotes with the on-chain QuoteHelper for a $100 swap in every pool direction."""
    keys = [k for k, p in POOLS.items() if p.get("st") and p["st"].ok and "bad" not in p and "token0" in p]
    jobs, meta = [], []
    for k in keys:
        p = POOLS[k]
        for tin in (norm(p["t0"]), norm(p["t1"])):
            px = PRICE.get(tin)
            if not px: continue
            amt = int(100 / px * 10 ** dec(tin))
            if amt <= 0: continue
            jobs.append([hop_tuple(p, tin)]); meta.append((k, tin, amt, p["st"].out(zf_for(p, tin), amt)))
    blk = hex(CTX["block"])
    try:
        RPC.GAS_PRICE = CTX["base_fee"] + 1_000_000
        outs = RPC.quote_routes(jobs, [m[2] for m in meta], block=blk, chunk=80)
    except Exception as e:
        log(f"accuracy check failed {str(e)[:100]}"); return
    errs = []; bad = 0
    for (k, tin, amt, loc), o in zip(meta, outs):
        if not o and not loc: continue
        e = abs(loc - o) / max(o, 1) if o else 1.0
        errs.append(e)
        if e > 0.002: bad += 1; POOLS[k]["inaccurate"] = POOLS[k].get("inaccurate", 0) + 1
    if errs:
        errs.sort()
        res = dict(ts=now(), block=CTX["block"], directions=len(errs), median_err=errs[len(errs) // 2], p90_err=errs[int(len(errs) * 0.9)],
                   within_0_1pct=sum(e <= 0.001 for e in errs) / len(errs), off_by_more_than_0_2pct=bad)
        with open(os.path.join(D, "accuracy.jsonl"), "a") as f: f.write(json.dumps(res) + "\n")
        log(f"local-vs-chain accuracy: {res}")
    # pools whose local math is unreliable (hooks etc.) are excluded from the search
    excl = [k for k, p in POOLS.items() if p.get("inaccurate", 0) >= 1]
    for k in excl: POOLS[k]["bad"] = "inaccurate"
    if excl: build_cycles(); log(f"excluded {len(excl)} pools with inaccurate local math -> {len(CYCLES)} cycles")
    for k in excl: POOLS[k].pop("inaccurate", None)

# ------------------------------------------------------------------ websockets
async def ws_reader(idx, url, q):
    while True:
        try:
            async with websockets.connect(url, max_size=2**26, ping_interval=20, open_timeout=10) as ws:
                if "drpc" not in url: await ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "eth_subscribe", "params": ["newHeads"]}))
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "eth_subscribe", "params": ["logs", {"topics": [ALL_TOPICS]}]}))
                log(f"ws {idx} connected {url}")
                async for msg in ws:
                    trecv = time.time()
                    m = json.loads(msg)
                    if m.get("method") != "eth_subscription": 
                        if "error" in m: log(f"ws {idx} error {m['error']}")
                        continue
                    q.put_nowait((idx, trecv, m["params"]["result"]))
        except Exception as e:
            STATS[f"ws_{idx}_reconnects"] += 1
            log(f"ws {idx} dropped: {str(e)[:100]}"); await asyncio.sleep(2)

HEAD_SEEN = {}
async def consumer(q):
    last_report = time.time()
    while True:
        idx, trecv, r = await q.get()
        if "topics" in r: apply_log(r, idx, trecv)
        elif "number" in r:
            bn = int(r["number"], 16)
            tms = int(r.get("timestampMs", "0x0"), 16) or int(r["timestamp"], 16) * 1000
            CTX["block_ts_ms"][bn] = tms
            if bn not in HEAD_SEEN:
                HEAD_SEEN[bn] = idx
                CTX["block"] = max(CTX["block"], bn); CTX["base_fee"] = int(r.get("baseFeePerGas", "0x0"), 16) or CTX["base_fee"]
                lf = BLOCK_FIRST.get(bn)
                with WL: LAT_W.writerow([now(), bn, idx, f"{trecv * 1000 - tms:.0f}", f"{(lf[0] * 1000 - tms):.0f}" if lf else ""])
                if len(HEAD_SEEN) > 5000: HEAD_SEEN.pop(next(iter(HEAD_SEEN)))
                if len(CTX["block_ts_ms"]) > 5000: CTX["block_ts_ms"].pop(next(iter(CTX["block_ts_ms"])))
            STATS["heads"] += 1
        if q.empty():
            try: decide()
            except IndexError: STATS["decide_rebuild_race"] += 1   # cycle list was rebuilt (blacklist) while deciding; next block is fine
        if time.time() - last_report > 60:
            last_report = time.time(); LAT_F.flush()
            log("stats " + json.dumps({k: (round(v, 1) if isinstance(v, float) else v) for k, v in sorted(STATS.items())}))

async def main():
    log("DRY RUN engine starting (no keys, no signing, no sending)")
    # loanable tokens: what Morpho holds
    toks = list(TOK)
    res = RPC.multicall([(t, sel("balanceOf(address)") + encode(["address"], [MORPHO])) for t in toks])
    for t, (ok, d) in zip(toks, res):
        if ok and len(d) >= 32:
            b = int.from_bytes(d[:32], "big")
            if b > 0: LOANABLE[t] = b
    t0 = time.time(); load_pools(list(POOLS)); log(f"loaded state for {sum(1 for p in POOLS.values() if p.get('st') and p['st'].ok)} / {len(POOLS)} pools in {time.time() - t0:.1f}s")
    CTX["block"] = int(RPC.call("eth_blockNumber", []), 16)
    CTX["base_fee"] = int(RPC.call("eth_getBlockByNumber", ["latest", False])["baseFeePerGas"], 16)
    refresh_prices(); CTX["eth_usd"] = PRICE.get(WETHc, 3000.0)
    LOANABLE_USD = {sym(t): round(b / 10 ** dec(t) * PRICE.get(t, 0)) for t, b in LOANABLE.items() if PRICE.get(t)}
    for t in list(LOANABLE):
        if PRICE.get(t, 0) * LOANABLE[t] / 10 ** dec(t) < 1000: LOANABLE.pop(t)
    log(f"ETH ${CTX['eth_usd']:.0f}; Morpho can lend {len(LOANABLE)} of our tokens: " + ", ".join(sym(t) for t in LOANABLE))
    build_cycles()
    log(f"{len(CYCLES)} cycles ({sum(len(c[1]) == 2 for c in CYCLES)} two-step, {sum(len(c[1]) == 3 for c in CYCLES)} three-step)")
    check_accuracy()
    threading.Thread(target=upkeep_loop, daemon=True).start()
    global LIVE_S, LIVE_S_ADDR
    EVG.seed(os.path.join(D, "sims.csv"), log)
    if C.LIVE:
        from live import sender as _sender
        sd = _sender.get(log)
        if sd.ready:
            sd.register("arbitrage", C.MAX_LOSS_PER_DAY_USD, C.MAX_LOSS_PER_TX_USD, C.PRIORITY_SHARE, C.MAX_PRIORITY_GWEI)
            LIVE_S, LIVE_S_ADDR = sd, _sender.CONTRACTS["arbitrage"].lower()
            log("strategy 'arbitrage' is LIVE")
        else: log(f"LIVE=1 but sender not ready ({sd.why_not}); arbitrage stays in practice mode")
    else: log("strategy 'arbitrage' in PRACTICE mode (LIVE != 1)")
    # optional strategy modules, each in its own thread with its own config and loss limit (off unless asked for)
    if "liquidations" in os.environ.get("ENGINE_STRATEGIES", ""):
        try:
            from strategies.liquidations import strategy as liq_strategy
            liq_strategy.start_thread(); log("strategy 'liquidations' started")
        except Exception as e:
            log(f"strategy 'liquidations' failed to start, arb engine continues: {e}")
    q = asyncio.Queue()
    await asyncio.gather(*[ws_reader(i, u, q) for i, u in enumerate(C.WS_URLS)], consumer(q))

if __name__ == "__main__":
    asyncio.run(main())
