"""
SCANNER V2 (Base) — READ-ONLY, event-driven, 0%-fee flash loan math.

Plain words: we watch ~450 pools that the pro bots actually trade (incl.
tokenized stocks, stablecoins, LSTs, Uniswap V4), plus every brand-new pool.
Every time a block contains a swap in one of our pools, we re-price every
2-step and 3-step loop that touches that pool *at that exact block*. If a loop
gives back more than it started with, after gas, it's a profitable gap.
Borrowing is via Morpho Blue flash loans = 0% fee, so the only cost is gas.

Safety: only eth_blockNumber / eth_getLogs / eth_call (with a code override
for our quote helper). No keys, no wallet, no transactions.
"""
import csv, json, os, sys, time, collections, itertools, traceback
from datetime import datetime, timezone
sys.path.insert(0, os.path.dirname(__file__))
from chain import *

D = os.path.join(ROOT, "data2")
RPC = Rpc(["https://base-rpc.publicnode.com", "https://base.drpc.org", "https://base-rpc.publicnode.com", "https://mainnet.base.org"])
LOGRPC = ["https://gateway.tenderly.co/public/base", "https://base.drpc.org", "https://base.gateway.tenderly.co"]  # topic-only getLogs
START = [to_checksum_address(WETH), to_checksum_address(USDC)]   # Morpho holds $100M+ of both
SIZES_USD = [25, 100, 500, 2_000, 10_000, 50_000]
PROBE_USD = 5
GAS_2HOP, GAS_3HOP = 500_000, 620_000   # measured on the Base fork test (FlashArbV2 + Morpho/Balancer: 379k-779k)
MAX_BLOCKS_PER_POLL = 60
from concurrent.futures import ThreadPoolExecutor
POOL_EX = ThreadPoolExecutor(6)
import threading
WLOCK = threading.Lock()

T_V2 = topic("Swap(address,uint256,uint256,uint256,uint256,address)")
T_V3 = topic("Swap(address,address,int256,int256,uint160,uint128,int24)")
T_PCS = topic("Swap(address,address,int256,int256,uint160,uint128,int24,uint128,uint128)")
T_SOL = topic("Swap(address,address,uint256,uint256,uint256,uint256)")
T_V4 = topic("Swap(bytes32,address,int128,int128,uint160,uint128,int24,uint24)")
# pool-creation watchers
F_UNI3 = "0x33128a8fC17869897dcE68Ed026d694621f6FDfD"; F_PCS3 = "0x0BFbCF9fa4f9C56B0F40a671Ad40E0805A091865"
F_SLIP = "0x5e7BB104d84c7CB9B682AaC2F3d509f5F406809A"; F_AERO = "0x420DD381b31aEf6683db6B902084cB0FFECe40Da"
F_UNI2 = "0x8909Dc15e40173Ff4699343b6eB8132c65e18eC6"
T_PC3 = topic("PoolCreated(address,address,uint24,int24,address)")
T_PCSLIP = topic("PoolCreated(address,address,int24,address)")
T_PCAERO = topic("PoolCreated(address,address,bool,address,uint256)")
T_PAIR = topic("PairCreated(address,address,address,uint256)")
T_V4INIT = topic("Initialize(bytes32,address,address,uint24,int24,address,uint160,int24)")

def now(): return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
def log(m): print(f"[{datetime.now().strftime('%H:%M:%S')}] {m}", flush=True)
def norm(t): return to_checksum_address(WETH) if t == ZERO else t   # native ETH == WETH node

U = json.load(open(os.path.join(D, "universe.json")))
TOK = {k: tuple(v) for k, v in U["tokens"].items()}
POOLS = {}   # key -> pool dict ; key = address (or v4 id)
for p in U["pools"]:
    POOLS[p.get("v4id") or p["pool"].lower()] = p

def sym(t): return TOK.get(t, (t[:6], 18))[0]
def hop(p, tin):
    """Build a Hop tuple for pool p, selling token tin (graph node). Handles native ETH in V4."""
    t0, t1 = p["t0"], p["t1"]
    if norm(t0) == tin: a, b = t0, t1
    else: a, b = t1, t0
    if p["kind"] != 3:
        a, b = norm(a), norm(b)
    return (p["kind"], p["pool"], a, b, p["fee"], p["ts"], p["hooks"])

ROUTES = []          # list of (route_id, start, [pool keys], [hop tuples], label)
BY_POOL = collections.defaultdict(set)
def build_routes():
    ROUTES.clear(); BY_POOL.clear()
    adj = collections.defaultdict(list)   # token -> [(pool key, other token)]
    for k, p in POOLS.items():
        a, b = norm(p["t0"]), norm(p["t1"])
        if a == b: continue
        adj[a].append((k, b)); adj[b].append((k, a))
    seen = set()
    for s in START:
        for k1, x in adj[s]:
            for k2, y in adj[x]:
                if k2 == k1: continue
                if y == s:   # 2-step loop
                    sig = min((k1, k2), (k2, k1)) if False else (k1, k2)
                    sig = min(sig, sig[1:] + sig[:1])
                    if sig not in seen:
                        seen.add(sig); ROUTES.append((s, [k1, k2], [x]))
                    continue
                for k3, z in adj[y]:
                    if z != s or k3 in (k1, k2): continue
                    sig = (k1, k2, k3)
                    sig = min(sig, sig[1:] + sig[:1], sig[2:] + sig[:2])   # same cycle, different start = one loop
                    if sig not in seen:
                        seen.add(sig); ROUTES.append((s, [k1, k2, k3], [x, y]))
    for i, (s, ks, mids) in enumerate(ROUTES):
        for k in ks: BY_POOL[k].add(i)

def route_hops(i):
    s, ks, mids = ROUTES[i]
    toks = [s] + mids
    return [hop(POOLS[k], toks[j]) for j, k in enumerate(ks)]
def route_label(i):
    s, ks, mids = ROUTES[i]
    toks = [s] + mids + [s]
    return " > ".join(sym(t) for t in toks) + " | " + " , ".join(POOLS[k]["label"] for k in ks)

def writer(name, cols):
    path = os.path.join(D, name); new = not os.path.exists(path)
    f = open(path, "a", newline=""); w = csv.writer(f)
    if new: w.writerow(cols); f.flush()
    return f, w

def main():
    build_routes()
    log(f"universe: {len(POOLS)} pools, {len(ROUTES)} loops ({sum(len(r[1])==2 for r in ROUTES)} two-step, {sum(len(r[1])==3 for r in ROUTES)} three-step)")
    gf, gw = writer("gaps.csv", ["ts_utc", "block", "head_lag", "route", "steps", "start", "probe_bps", "best_size_usd", "gross_usd", "gas_usd", "net_usd", "profitable_after_gas", "net_by_size", "hops_json"])
    ef, ew = writer("evals.csv", ["ts_utc", "block", "head", "pools_swapped", "loops_checked", "loops_positive", "best_bps", "eth_usd", "gas_gwei"])
    nf, nw = writer("new_pools.csv", ["ts_utc", "block", "type", "pool_or_id", "token0", "token1", "fee_or_ts", "added_loops"])
    cf, cw = writer("coverage.csv", ["ts_utc", "from_block", "to_block", "blocks", "blocks_with_swaps", "blocks_evaluated"])
    head = int(RPC.call("eth_blockNumber", []), 16); nxt = head
    eth_usd, gas_wei, l1_usd, last_px = 1480.0, 6e6, 0.001, 0
    Rpc.GAS_PRICE = int(RPC.call("eth_gasPrice", []), 16)
    q = RPC.quote_routes([[(1, "0xd0b53D9277642d899DF5C87A3966A349A798F224", to_checksum_address(WETH), to_checksum_address(USDC), 0, 0, ZERO)]], [10**18])
    eth_usd = q[0] / 1e6
    bootstrap_prices(eth_usd)
    refresh_rates(list(POOLS), "latest")
    log(f"initial rates for {sum(1 for v in RATE.values() if v)} pool directions")
    addr_list = sorted({p["pool"] for p in POOLS.values() if p["kind"] != 3})
    v4ids = sorted({k for k, p in POOLS.items() if p["kind"] == 3})
    while True:
        t0 = time.time()
        try:
            head = int(RPC.call("eth_blockNumber", []), 16)
            if head < nxt: time.sleep(0.3); continue
            frm, to = nxt, head
            if time.time() - last_px > 30:   # refresh ETH price, gas price, L1 fee
                q = RPC.quote_routes([[(1, "0xd0b53D9277642d899DF5C87A3966A349A798F224", to_checksum_address(WETH), to_checksum_address(USDC), 0, 0, ZERO)]], [10**18])
                eth_usd = q[0] / 1e6 or eth_usd
                gas_wei = int(RPC.call("eth_gasPrice", []), 16)
                Rpc.GAS_PRICE = gas_wei
                r = RPC.multicall([("0x420000000000000000000000000000000000000F", sel("getL1FeeUpperBound(uint256)") + encode(["uint256"], [600]))])
                l1_usd = decode(["uint256"], r[0][1])[0] / 1e18 * eth_usd if r[0][0] else l1_usd
                last_px = time.time()
            # 1) swaps in watched pools, per block
            if to - frm > 60: frm = to - 60   # fell behind: skip ahead (counted in coverage)
            allg = RPC.call("eth_getLogs", [{"fromBlock": hex(frm), "toBlock": hex(to),
                                             "topics": [[T_V2, T_V3, T_PCS, T_SOL, T_V4, T_PC3, T_PCSLIP, T_PCAERO, T_PAIR, T_V4INIT]]}], urls=LOGRPC)
            touched = collections.defaultdict(set); newl = []; swapblocks_all = set()
            factories = {F_UNI3.lower(), F_PCS3.lower(), F_SLIP.lower(), F_AERO.lower(), F_UNI2.lower(), V4_PM.lower()}
            for l in allg:
                t, a, bn = l["topics"][0], l["address"].lower(), int(l["blockNumber"], 16)
                if t in (T_PC3, T_PCSLIP, T_PCAERO, T_PAIR, T_V4INIT):
                    if a in factories: newl.append(l)
                    continue
                swapblocks_all.add(bn)
                k = l["topics"][1] if t == T_V4 and a == V4_PM.lower() else a
                if k in POOLS: touched[bn].add(k)
            if newl: handle_new_pools(newl, nw, addr_list, v4ids); nf.flush()
            # 3) evaluate each block that had a swap (newest first if backlog)
            blocks = sorted(touched)
            evalb = blocks[-MAX_BLOCKS_PER_POLL:]
            futs = [POOL_EX.submit(evaluate, b, head, touched[b], eth_usd, gas_wei, l1_usd, gw, ew) for b in evalb]
            done = 0
            for f in futs:
                try: f.result(); done += 1
                except Exception as e: log(f"eval error {str(e)[:120]}")
            evalb = evalb[:done] if done < len(evalb) else evalb
            cw.writerow([now(), frm, to, to - nxt + 1, len(blocks), len(evalb)])
            nxt = to + 1
            gf.flush(); ef.flush(); cf.flush()
        except Exception as e:
            log(f"error: {str(e)[:200]}"); time.sleep(2)
        time.sleep(max(0, 0.4 - (time.time() - t0)))

def usd_per(s, eth_usd): return eth_usd if s == to_checksum_address(WETH) else 1.0

PRICE = {}   # token -> USD (rough, for probe sizing)
RATE_BLK = {}
RATE = {}    # (pool key, tokenIn node) -> out/in at a ~$5 probe (raw units), incl. fees & tiny impact

def probe_amt(t):
    px = PRICE.get(t)
    if not px: return 0
    return max(1, int(PROBE_USD / px * 10 ** TOK.get(t, ("", 18))[1]))

def refresh_rates(keys, blk):
    jobs, meta = [], []
    for k in keys:
        p = POOLS[k]
        for tin in (norm(p["t0"]), norm(p["t1"])):
            a = probe_amt(tin)
            if a: jobs.append([hop(p, tin)]); meta.append((k, tin, a))
    if not jobs: return
    outs = RPC.quote_routes(jobs, [m[2] for m in meta], block=blk, chunk=120)
    for (k, tin, a), o in zip(meta, outs):
        old = RATE_BLK.get((k, tin), -1)
        if blk == "latest" or int(blk, 16) >= old:
            RATE[(k, tin)] = o / a if o else 0.0
            RATE_BLK[(k, tin)] = 0 if blk == "latest" else int(blk, 16)

def bootstrap_prices(eth_usd):
    PRICE[to_checksum_address(USDC)] = 1.0; PRICE[to_checksum_address(WETH)] = eth_usd
    for _ in range(4):   # spread prices outward through pools from USDC/WETH
        jobs, meta = [], []
        for k, p in POOLS.items():
            a, b = norm(p["t0"]), norm(p["t1"])
            for x, y in ((a, b), (b, a)):
                if x in PRICE and y not in PRICE:
                    jobs.append([hop(p, x)]); meta.append((x, y, probe_amt(x)))
        if not jobs: break
        outs = RPC.quote_routes(jobs, [m[2] for m in meta], chunk=120)
        cand = collections.defaultdict(list)
        for (x, y, amt), o in zip(meta, outs):
            if o: cand[y].append(PROBE_USD / (o / 10 ** TOK.get(y, ("", 18))[1]))
        for y, v in cand.items():
            v.sort(); PRICE[y] = v[len(v) // 2]
    log(f"priced {len(PRICE)} tokens")

def loop_rate(i):
    s, ks, mids = ROUTES[i]
    toks = [s] + mids
    r = 1.0
    for j, k in enumerate(ks):
        r *= RATE.get((k, toks[j]), 0.0)
        if r == 0: return 0.0
    return r

def evaluate(b, head, pools_swapped, eth_usd, gas_wei, l1_usd, gw, ew):
    blk = hex(b)
    refresh_rates(pools_swapped, blk)
    rids = set()
    for k in pools_swapped: rids |= BY_POOL.get(k, set())
    pos = []; best = -1e9
    for i in rids:
        r = loop_rate(i)
        if r <= 0: continue
        bps = (r - 1) * 1e4
        if bps > best: best = bps
        if 0 < bps < 5000: pos.append((i, bps))   # >50% = broken/illiquid quote, ignore
    with WLOCK: ew.writerow([now(), b, head, len(pools_swapped), len(rids), len(pos), f"{best:.2f}", f"{eth_usd:.2f}", f"{gas_wei/1e9:.5f}"])
    if not pos: return
    pos.sort(key=lambda x: -x[1]); pos = pos[:25]
    jobs, meta = [], []
    for i, bps in pos:
        s = ROUTES[i][0]; dec = TOK.get(s, ("", 18))[1]; px = usd_per(s, eth_usd)
        for sz in SIZES_USD:
            jobs.append(route_hops(i)); meta.append((i, bps, sz, int(sz / px * 10 ** dec), px, dec))
    outs = RPC.quote_routes(jobs, [m[3] for m in meta], block=blk, chunk=60)
    res = collections.defaultdict(list)
    for m, o in zip(meta, outs):
        i, bps, sz, amt, px, dec = m
        steps = len(ROUTES[i][1])
        gas = (GAS_2HOP if steps == 2 else GAS_3HOP) * gas_wei / 1e18 * eth_usd + l1_usd
        gross = (o - amt) / 10 ** dec * px if o else -sz
        res[i].append((sz, gross, gas, gross - gas, bps))
    for i, rows in res.items():
        bs = max(rows, key=lambda r: r[3])
        with WLOCK: gw.writerow([now(), b, head - b, route_label(i), len(ROUTES[i][1]), sym(ROUTES[i][0]), f"{rows[0][4]:.2f}", bs[0],
                     f"{bs[1]:.4f}", f"{bs[2]:.4f}", f"{bs[3]:.4f}", int(bs[3] > 0), ";".join(f"{r[0]}:{r[3]:.3f}" for r in rows), json.dumps(route_hops(i))])
        if bs[3] > 0:
            log(f"*** PROFITABLE after gas: block {b} {route_label(i)} size ${bs[0]} net ${bs[3]:.3f}")

def handle_new_pools(newl, nw, addr_list, v4ids):
    added = 0
    for l in newl:
        t = l["topics"][0]; a = l["address"].lower(); b = int(l["blockNumber"], 16)
        try:
            if t == T_V4INIT:
                pid = l["topics"][1]; c0 = to_checksum_address("0x" + l["topics"][2][-40:]); c1 = to_checksum_address("0x" + l["topics"][3][-40:])
                fee, tsp, hooks, _, _ = decode(["uint24", "int24", "address", "uint160", "int24"], bytes.fromhex(l["data"][2:]))
                p = dict(kind=3, pool=V4_PM, t0=c0, t1=c1, fee=fee, ts=tsp, hooks=to_checksum_address(hooks), hits=0,
                         label=f"NEW-UniV4-{fee}-ts{tsp}", v4id=pid); key = pid; typ = "UniV4"; fz = f"{fee}/{tsp}"
            else:
                c0 = to_checksum_address("0x" + l["topics"][1][-40:]); c1 = to_checksum_address("0x" + l["topics"][2][-40:])
                data = bytes.fromhex(l["data"][2:])
                if t == T_PC3:
                    tsp, pool = decode(["int24", "address"], data); fee = int(l["topics"][3], 16)
                    p = dict(kind=1, fee=fee); typ = "PancakeV3" if a == F_PCS3.lower() else "UniV3"; fz = fee
                elif t == T_PCSLIP:
                    pool = decode(["address"], data)[0]; p = dict(kind=1, fee=0); typ = "AeroCL"; fz = int(l["topics"][3], 16)
                elif t == T_PCAERO:
                    pool, _ = decode(["address", "uint256"], data); p = dict(kind=2, fee=0); typ = "Aerodrome"; fz = "stable" if int(l["topics"][3], 16) else "volatile"
                else:
                    pool, _ = decode(["address", "uint256"], data); p = dict(kind=0, fee=3000); typ = "UniV2"; fz = 3000
                pool = to_checksum_address(pool)
                p.update(pool=pool, t0=c0, t1=c1, ts=0, hooks=ZERO, hits=0, label=f"NEW-{typ}"); key = pool.lower()
            before = len(ROUTES)
            for c in (c0, c1):
                if c not in TOK and c != ZERO:
                    try:
                        r = RPC.multicall([(c, sel("symbol()")), (c, sel("decimals()"))])
                        TOK[c] = (decode(["string"], r[0][1])[0] if r[0][0] else c[:6], decode(["uint8"], r[1][1][:32])[0] if r[1][0] else 18)
                    except Exception:
                        TOK[c] = (c[:6], 18)
            POOLS[key] = p
            for x, y in ((norm(c0), norm(c1)), (norm(c1), norm(c0))):
                if x in PRICE and y not in PRICE:
                    o = RPC.quote_routes([[hop(p, x)]], [probe_amt(x)])[0]
                    if o: PRICE[y] = PROBE_USD / (o / 10 ** TOK.get(y, ("", 18))[1])
            refresh_rates([key], "latest")
            if p["kind"] == 3: v4ids.append(key)
            else: addr_list.append(p["pool"])
            build_routes()
            n_new = len(BY_POOL.get(key, ()))
            nw.writerow([now(), b, typ, key, sym(c0), sym(c1), fz, n_new]); added += 1
            log(f"new pool {typ} {sym(c0)}/{sym(c1)} -> {n_new} loops")
        except Exception as e:
            log(f"new-pool parse error {str(e)[:100]}")
    return added

if __name__ == "__main__":
    main()
