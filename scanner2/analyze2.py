"""Summarize scanner v2 output -> prints text and writes data2/summary.json (used by the dashboard)."""
import csv, json, os, collections, statistics as st
from datetime import datetime
D = os.path.join(os.path.dirname(__file__), "..", "data2")
ts = lambda s: datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ")
gaps = list(csv.DictReader(open(os.path.join(D, "gaps.csv"))))
ev = list(csv.DictReader(open(os.path.join(D, "evals.csv"))))
cov = list(csv.DictReader(open(os.path.join(D, "coverage.csv"))))
newp = list(csv.DictReader(open(os.path.join(D, "new_pools.csv"))))
BLOCK_S = 0.2
t0, t1 = ts(cov[0]["ts_utc"]), ts(cov[-1]["ts_utc"])
blocks = sum(int(c["to_block"]) - int(c["from_block"]) + 1 for c in cov)
skipped = sum(int(c["blocks"]) - (int(c["to_block"]) - int(c["from_block"]) + 1) for c in cov)
_ts = [ts(c["ts_utc"]) for c in cov]
paused_s = sum((_ts[i] - _ts[i - 1]).total_seconds() for i in range(1, len(_ts)) if (_ts[i] - _ts[i - 1]).total_seconds() > 30)
swapb = sum(int(c["blocks_with_swaps"]) for c in cov); evb = sum(int(c["blocks_evaluated"]) for c in cov)
loops_checked = sum(int(e["loops_checked"]) for e in ev)
def tokens(route): return route.split(" | ")[0]
def pairkey(route):
    t = route.split(" | ")[0].split(" > ")
    return "/".join(sorted(set(t)))
# episodes: same route, rows within 25 blocks (~5 s) of each other
by = collections.defaultdict(list)
for g in gaps: by[g["route"]].append(g)
eps = []
for r, rows in by.items():
    rows.sort(key=lambda x: int(x["block"]))
    cur = [rows[0]]
    for x in rows[1:]:
        if int(x["block"]) - int(cur[-1]["block"]) <= 25: cur.append(x)
        else: eps.append(cur); cur = [x]
    eps.append(cur)
def ep_info(e):
    nets = [float(x["net_usd"]) for x in e]
    return dict(route=e[0]["route"], pair=pairkey(e[0]["route"]), steps=int(e[0]["steps"]), first_block=int(e[0]["block"]), last_block=int(e[-1]["block"]),
                blocks=int(e[-1]["block"]) - int(e[0]["block"]) + 1, seconds=(int(e[-1]["block"]) - int(e[0]["block"]) + 1) * BLOCK_S,
                rows=len(e), best_net=max(nets), best_gross=max(float(x["gross_usd"]) for x in e), profitable=any(x["profitable_after_gas"] == "1" for x in e),
                best_size=max(e, key=lambda x: float(x["net_usd"]))["best_size_usd"], ts=e[0]["ts_utc"])
E = [ep_info(e) for e in eps]
P = [e for e in E if e["profitable"]]
prow = [g for g in gaps if g["profitable_after_gas"] == "1"]
# timeline (5-min buckets)
tl = collections.defaultdict(lambda: [0, 0])
for e in E:
    k = ts(e["ts"]).replace(second=0, minute=ts(e["ts"]).minute // 5 * 5).strftime("%H:%M")
    tl[k][0] += 1; tl[k][1] += int(e["profitable"])
bypair = collections.defaultdict(lambda: [0, 0, 0.0])
for e in E:
    bypair[e["pair"]][0] += 1; bypair[e["pair"]][1] += int(e["profitable"]); bypair[e["pair"]][2] += max(e["best_net"], 0)
summary = dict(
    window_utc=[cov[0]["ts_utc"], cov[-1]["ts_utc"]], minutes=round((t1 - t0).total_seconds() / 60, 1),
    active_minutes=round(((t1 - t0).total_seconds() - paused_s) / 60, 1), paused_minutes=round(paused_s / 60, 1), blocks_skipped_while_paused=skipped,
    blocks=blocks, blocks_with_swaps_in_watched_pools=swapb, blocks_evaluated=evb,
    coverage_of_swap_blocks=round(evb / swapb, 4) if swapb else 0, evaluations=len(ev), loop_checks=loops_checked,
    gap_rows=len(gaps), gap_episodes=len(E), profitable_rows=len(prow), profitable_episodes=len(P),
    profitable_total_best_net_usd=round(sum(e["best_net"] for e in P), 4),
    median_episode_seconds=st.median([e["seconds"] for e in E]) if E else 0,
    median_profitable_episode_seconds=st.median([e["seconds"] for e in P]) if P else 0,
    max_episode_seconds=max([e["seconds"] for e in E]) if E else 0,
    median_gap_bps=st.median([float(g["probe_bps"]) for g in gaps]) if gaps else 0,
    median_best_net_profitable=st.median([e["best_net"] for e in P]) if P else 0,
    max_best_net=max([e["best_net"] for e in E]) if E else 0,
    steps_split={s: sum(1 for e in E if e["steps"] == s) for s in (2, 3)},
    profitable_steps_split={s: sum(1 for e in P if e["steps"] == s) for s in (2, 3)},
    size_of_profitable=dict(collections.Counter(e["best_size"] for e in P)),
    by_pair=sorted([[k, v[0], v[1], round(v[2], 4)] for k, v in bypair.items()], key=lambda x: -x[1])[:15],
    timeline=sorted([[k, v[0], v[1]] for k, v in tl.items()]),
    top=sorted([{k: e[k] for k in ("ts", "route", "steps", "best_size", "best_net", "best_gross", "seconds", "first_block")} for e in P], key=lambda x: -x["best_net"])[:15],
    new_pools=len(newp), new_pools_with_loops=sum(1 for n in newp if int(n["added_loops"]) > 0),
    new_pool_types=dict(collections.Counter(n["type"] for n in newp)),
    gaps_on_new_pools=sum(1 for e in E if "NEW-" in e["route"]), profitable_on_new_pools=sum(1 for e in P if "NEW-" in e["route"]),
)
json.dump(summary, open(os.path.join(D, "summary.json"), "w"), indent=1)
for k, v in summary.items():
    if k not in ("timeline", "top", "by_pair"): print(f"{k}: {v}")
print("by pair (episodes, profitable, sum best net $):"); [print("  ", x) for x in summary["by_pair"]]
print("top profitable:"); [print("  ", x) for x in summary["top"][:10]]
