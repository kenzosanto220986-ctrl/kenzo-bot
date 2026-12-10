"""
Build the v2 scanner's pool universe from PUBLIC data: every pool that the
competing bots actually traded in (from research/arbs_base.json receipts),
plus pools for tokenized stocks and stable/LST tokens found there.
Output: data2/universe.json
"""
import json, os, sys, collections
sys.path.insert(0, os.path.dirname(__file__))
from chain import *

RX = Rpc(["https://base-rpc.publicnode.com", "https://base.drpc.org", "https://mainnet.base.org"])
T_V2 = topic("Swap(address,uint256,uint256,uint256,uint256,address)")
T_V3 = topic("Swap(address,address,int256,int256,uint160,uint128,int24)")
T_PCS = topic("Swap(address,address,int256,int256,uint160,uint128,int24,uint128,uint128)")
T_SOL = topic("Swap(address,address,uint256,uint256,uint256,uint256)")
T_V4 = topic("Swap(bytes32,address,int128,int128,uint160,uint128,int24,uint24)")
V2_FEES = {  # factory -> fee in millionths (only factories we know)
    "0x8909dc15e40173ff4699343b6eb8132c65e18ec6": 3000,  # Uniswap V2
    "0x71524b4f93c58fcbf659783284e38825f0622859": 3000,  # SushiSwap V2
    "0x02a84c1b3bbd7401a5f7fa98a384ebc70bb5749e": 2500,  # PancakeSwap V2
    "0xfda619b6d20975be80a10332cd39b9a4b0faa8bb": 2500,  # BaseSwap
}
os.makedirs(os.path.join(ROOT, "data2"), exist_ok=True)
arbs = json.load(open(os.path.join(ROOT, "research/arbs_base.json")))["arbs"]
hashes = [a["hash"] for a in arbs]
seen = collections.Counter(); kinds = {}; v4ids = collections.Counter()
for i, h in enumerate(hashes):
    try:
        rc = RX.call("eth_getTransactionReceipt", [h])
    except Exception:
        continue
    for l in rc["logs"]:
        t = l["topics"][0] if l["topics"] else None
        a = l["address"].lower()
        if t == T_V4 and a == V4_PM.lower():
            v4ids[l["topics"][1]] += 1
        elif t in (T_V2, T_V3, T_PCS, T_SOL):
            seen[a] += 1; kinds[a] = t
    if i % 200 == 0: print("receipts", i, len(seen), len(v4ids), flush=True)

pools = []
addrs = list(seen)
calls = []
for a in addrs:
    calls += [(a, sel("token0()")), (a, sel("token1()")), (a, sel("factory()")), (a, sel("fee()"))]
res = RX.multicall(calls)
for j, a in enumerate(addrs):
    (o0, t0), (o1, t1), (o2, fa), (o3, fe) = res[4 * j:4 * j + 4]
    if not (o0 and o1): continue
    t0 = to_checksum_address(decode(["address"], t0)[0]); t1 = to_checksum_address(decode(["address"], t1)[0])
    fac = decode(["address"], fa)[0].lower() if o2 and len(fa) >= 32 else ""
    k = kinds[a]
    if k == T_V2:
        if fac not in V2_FEES: continue
        pools.append(dict(kind=0, pool=to_checksum_address(a), t0=t0, t1=t1, fee=V2_FEES[fac], ts=0, hooks=ZERO, hits=seen[a], label=f"V2fork-{fac[:6]}"))
    elif k in (T_V3, T_PCS):
        fee = decode(["uint24"], fe[:32])[0] if o3 and len(fe) >= 32 else 0
        pools.append(dict(kind=1, pool=to_checksum_address(a), t0=t0, t1=t1, fee=fee, ts=0, hooks=ZERO, hits=seen[a],
                          label=("PancakeV3" if k == T_PCS else "V3") + f"-{fac[:6]}-{fee}"))
    else:
        pools.append(dict(kind=2, pool=to_checksum_address(a), t0=t0, t1=t1, fee=0, ts=0, hooks=ZERO, hits=seen[a], label="Aerodrome-v2"))
# V4: recover PoolKey from the PositionManager's poolKeys(bytes25)
ids = list(v4ids)
res = RX.multicall([(V4_POSM, sel("poolKeys(bytes25)") + bytes.fromhex(i[2:52]) + b"\0" * 7) for i in ids])
for i, (ok, r) in zip(ids, res):
    if not ok or len(r) < 160: continue
    c0, c1, fee, tsp, hooks = decode(["address", "address", "uint24", "int24", "address"], r)
    if c1 == ZERO.lower() or int(c1, 16) == 0: continue
    pools.append(dict(kind=3, pool=V4_PM, t0=to_checksum_address(c0), t1=to_checksum_address(c1), fee=fee, ts=tsp,
                      hooks=to_checksum_address(hooks), hits=v4ids[i], label=f"UniV4-{fee}-ts{tsp}" + ("-hook" if int(hooks, 16) else ""), v4id=i))
# token symbols/decimals
toks = sorted({p["t0"] for p in pools} | {p["t1"] for p in pools})
toks = [t for t in toks if t != ZERO]
res = RX.multicall([(t, sel("symbol()")) for t in toks] + [(t, sel("decimals()")) for t in toks])
meta = {ZERO: ("ETH", 18)}
for k, t in enumerate(toks):
    ok, s = res[k]; ok2, d = res[len(toks) + k]
    try: sym = decode(["string"], s)[0] if ok else t[:8]
    except Exception: sym = t[:8]
    meta[t] = (sym, decode(["uint8"], d[:32])[0] if ok2 and len(d) >= 32 else 18)
json.dump({"pools": pools, "tokens": meta}, open(os.path.join(ROOT, "data2/universe.json"), "w"), indent=1)
print("pools", len(pools), collections.Counter(p["label"].split("-")[0] for p in pools), "tokens", len(meta))
