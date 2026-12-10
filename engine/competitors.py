"""For simulated trades that worked at block N but were gone after block N+1:
who took the gap in block N+1, at what tx position and what priority fee? (public data, read-only)"""
import csv, json, os, sys, collections, statistics as st
H = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(H, "..", "scanner2"))
from chain import Rpc, decode
RPC = Rpc(["https://base-rpc.publicnode.com", "https://base.drpc.org"])
HOP = "(uint8,address,address,address,uint24,int24,address)"
V4PM = "0x498581ff718922c3f8e6a244956af099b2652b2b"
calls = [json.loads(l) for l in open(os.path.join(H, "data/calldata.jsonl"))]
sims = list(csv.DictReader(open(os.path.join(H, "data/sims.csv"))))
# pair calldata rows with sims rows (same order of writing)
rows = []
for c, s in zip(calls, sims):
    if s["sim_ok"] == "1" and float(s["net_usd"]) > 0 and s["plus1_ok"] == "0":
        args = decode(["uint8", "address", "uint256", f"{HOP}[]", "uint256"], bytes.fromhex(c["calldata"][10:]))
        pools = {h[1].lower() for h in args[3] if h[0] != 3}
        if any(h[0] == 3 for h in args[3]): pools.add(V4PM)
        rows.append((int(s["decision_block"]), pools, float(s["net_usd"]), s["cycle"]))
seen_blocks = {}
out = []; takers = collections.Counter(); prios = []; idxs = []; nobody = 0
for blk, pools, net, cyc in rows[:300]:
    b = blk + 1
    if b not in seen_blocks:
        try:
            rc = RPC.call("eth_getBlockReceipts", [hex(b)])
            txs = {t["hash"]: t for t in RPC.call("eth_getBlockByNumber", [hex(b), True])["transactions"]}
            seen_blocks[b] = (rc, txs)
        except Exception as e:
            continue
    rc, txs = seen_blocks[b]
    hit = None
    for r in rc:
        if r["status"] != "0x1": continue
        if any(l["address"].lower() in pools for l in r["logs"]):
            hit = r; break
    if not hit: nobody += 1; continue
    tx = txs.get(hit["transactionHash"], {})
    base = int(RPC.call("eth_getBlockByNumber", [hex(b), False])["baseFeePerGas"], 16) if False else None
    eff = int(hit["effectiveGasPrice"], 16)
    prio = int(tx.get("maxPriorityFeePerGas", "0x0"), 16) if "maxPriorityFeePerGas" in tx else None
    to = (hit.get("to") or "").lower()
    takers[to] += 1; idxs.append(int(hit["transactionIndex"], 16))
    if prio is not None: prios.append(prio / 1e9)
    out.append(dict(block=b, cycle=cyc, our_net=net, taker_to=to, taker_from=hit["from"], tx_index=int(hit["transactionIndex"], 16),
                    prio_gwei=prio / 1e9 if prio is not None else None, gas_used=int(hit["gasUsed"], 16)))
res = dict(gaps_checked=len(out) + nobody, first_tx_touching_our_pools_found=len(out), no_tx_touched_pools=nobody,
           median_tx_index=st.median(idxs) if idxs else None, median_prio_gwei=st.median(prios) if prios else None,
           p90_prio_gwei=sorted(prios)[int(len(prios) * 0.9)] if prios else None, top_takers=takers.most_common(8))
json.dump(dict(summary=res, rows=out), open(os.path.join(H, "data/competitors.json"), "w"), indent=1)
print(json.dumps(res, indent=1))
