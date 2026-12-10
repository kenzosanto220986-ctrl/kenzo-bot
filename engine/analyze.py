"""Summarise the dry run -> data/summary.json"""
import csv, json, os, collections, statistics as st
from datetime import datetime
H = os.path.dirname(os.path.abspath(__file__)); D = os.path.join(H, "data")
P = lambda s: datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")
dec = list(csv.DictReader(open(os.path.join(D, "decisions.csv"))))
sims = list(csv.DictReader(open(os.path.join(D, "sims.csv"))))
lat = list(csv.DictReader(open(os.path.join(D, "latency.csv"))))
rtt = list(csv.DictReader(open(os.path.join(D, "rtt.csv"))))
acc = [json.loads(l) for l in open(os.path.join(D, "accuracy.jsonl"))]
t0, t1 = P(lat[0]["ts_utc"]), P(lat[-1]["ts_utc"]); mins = (t1 - t0).total_seconds() / 60
def q(v, p): v = sorted(v); return v[min(len(v) - 1, int(len(v) * p))] if v else None
ok = [s for s in sims if s["sim_ok"] == "1"]
prof = [s for s in sims if s["result"] == "profit"]
p1 = [s for s in prof if s.get("plus1_ok") == "1"]; p2 = [s for s in prof if s["plus2_ok"] == "1"]
# one trade per block (overlapping cycles share pools: only one could land)
best_blk = {}
for s in prof:
    b = s["decision_block"]
    if b not in best_blk or float(s["net_usd"]) > float(best_blk[b]["net_usd"]): best_blk[b] = s
best_blk_p1 = {}
for s in p1:
    b = s["decision_block"]
    if b not in best_blk_p1 or float(s["plus1_net_usd"]) > float(best_blk_p1[b]["plus1_net_usd"]): best_blk_p1[b] = s
sum_first = sum(float(s["net_usd"]) for s in best_blk.values())
sum_p1 = sum(max(0, float(s["plus1_net_usd"])) for s in best_blk_p1.values())
loss_rev = sum(float(s["tx_cost_usd"]) for s in sims if s["sim_ok"] != "1")
day = 1440 / mins
heads = [float(r["head_recv_lag_ms"]) for r in lat if r["head_recv_lag_ms"]]
logs_vs_head = [float(r["logs_first_recv_lag_ms"]) - float(r["head_recv_lag_ms"]) for r in lat if r["logs_first_recv_lag_ms"] and r["head_recv_lag_ms"]]
e2d = [float(r["event_to_decision_ms"]) for r in dec]; dms = [float(r["decide_ms"]) for r in dec]
srtt = [float(s["sim_rtt_ms"]) for s in sims]
rt = collections.defaultdict(list)
for r in rtt: rt[r["url"]].append(float(r["rtt_ms"]))
by_cycle = collections.Counter(s["cycle"].split(" | ")[0] for s in prof)
res = dict(
    minutes=round(mins, 1), blocks_seen=len(lat), decisions=len(dec), decision_blocks=len({r["block"] for r in dec}),
    sims=len(sims), sim_ok=len(ok), sim_profitable=len(prof), sim_loss_after_gas=sum(s["result"] == "loss" for s in sims),
    sim_reverted=sum(s["sim_ok"] != "1" for s in sims),
    revert_reasons=collections.Counter(s["result"].split("(")[-1][:22] for s in sims if s["sim_ok"] != "1").most_common(5),
    profitable_blocks=len(best_blk), still_profitable_next_block=len(p1), still_profitable_2_blocks=len(p2), next_block_blocks=len(best_blk_p1),
    net_if_first_every_time_usd=round(sum_first, 4), net_if_one_block_late_usd=round(sum_p1, 4),
    per_day_if_first_every_time_usd=round(sum_first * day, 2), per_day_if_one_block_late_usd=round(sum_p1 * day, 2),
    gas_wasted_on_reverts_usd_if_sent=round(loss_rev, 4),
    median_profit_per_profitable_sim=round(st.median(float(s["net_usd"]) for s in prof), 4) if prof else 0,
    max_profit=max((float(s["net_usd"]) for s in prof), default=0),
    median_loan_usd=st.median(float(s["loan_usd"]) for s in prof) if prof else 0,
    median_gas_used={n: st.median(int(s["gas_used"]) for s in ok if s["steps"] == str(n)) for n in (2, 3) if any(s["steps"] == str(n) for s in ok)},
    median_prio_gwei=st.median(float(s["prio_gwei"]) for s in prof) if prof else 0,
    median_tx_cost_usd=st.median(float(s["tx_cost_usd"]) for s in ok) if ok else 0,
    local_vs_sim_median_ratio=st.median(float(s["net_usd"]) / float(s["local_net_usd"]) for s in prof if float(s["local_net_usd"]) > 0) if prof else None,
    latency_ms=dict(decide_compute_median=q(dms, .5), decide_compute_p90=q(dms, .9), event_to_decision_median=q(e2d, .5), event_to_decision_p90=q(e2d, .9),
                    head_recv_minus_block_timestampMs_median=q(heads, .5), head_recv_minus_block_timestampMs_p90=q(heads, .9),
                    logs_after_head_median=q(logs_vs_head, .5), sim_roundtrip_median=q(srtt, .5),
                    http_rtt_median={u: q(v, .5) for u, v in rt.items()}),
    accuracy=acc, top_profitable_loops=by_cycle.most_common(8),
    best=[dict(block=s["decision_block"], cycle=s["cycle"], loan=s["loan_usd"], net=s["net_usd"], gas=s["gas_used"], next_block=s["plus1_ok"])
          for s in sorted(best_blk.values(), key=lambda s: -float(s["net_usd"]))[:10]],
)
json.dump(res, open(os.path.join(D, "summary.json"), "w"), indent=1, default=str)
print(json.dumps(res, indent=1, default=str))
