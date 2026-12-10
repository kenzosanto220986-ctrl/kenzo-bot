import csv, collections, statistics as st, json, itertools
R=list(csv.DictReader(open("../engine/data/sims.csv")))
f=lambda x:float(x) if x not in ("",None) else 0.0
rows=[]
for r in R:
    if r["sim_ok"]!="1": continue
    if f(r["net_usd"])<=0.001: continue
    toks,_,pools=r["cycle"].partition(" | ")
    rows.append(dict(net=f(r["net_usd"]),gross=f(r["sim_profit_usd"]),cost=f(r["tx_cost_usd"]),loan=f(r["loan_usd"]),steps=int(r["steps"]),p2=int(r["plus2_ok"]),n2=f(r["plus2_net_usd"]),
                     toks=toks.split(" > "),pools=[p.strip() for p in pools.split(" , ")],ts=r["ts_utc"]))
live=json.load(open("features.json"))
def lstat(sel): 
    return (len(sel), sum(x["win"] for x in sel), round(sum(x["net"] for x in sel),4))
def per_pool():
    agg=collections.defaultdict(list)
    for x in rows:
        for p in set(x["pools"]): agg[p].append(x)
    return agg
print("== practice pools (n>=15), sorted by mean net@+2")
out=[]
for p,sel in per_pool().items():
    if len(sel)>=15: out.append((st.mean(x["n2"] for x in sel),p,len(sel),sum(x["p2"] for x in sel)/len(sel)))
for m,p,n,pp in sorted(out,reverse=True)[:12]: print("%+.4f  %-30s n=%d P2=%.2f"%(m,p,n,pp))
print("== worst")
for m,p,n,pp in sorted(out)[:6]: print("%+.4f  %-30s n=%d P2=%.2f"%(m,p,n,pp))
print("== token-set families")
fam=collections.defaultdict(list)
for x in rows: fam[">".join(x["toks"])].append(x)
o=[(st.mean(x["n2"] for x in s),k,len(s),sum(x["p2"] for x in s)/len(s)) for k,s in fam.items() if len(s)>=10]
for m,k,n,pp in sorted(o,reverse=True)[:10]: print("%+.4f  %-34s n=%d P2=%.2f"%(m,k,n,pp))
for m,k,n,pp in sorted(o)[:5]: print("%+.4f  %-34s n=%d P2=%.2f"%(m,k,n,pp))
print("== any single slice with mean n2 > 0 ?  (min n=8)")
best=[]
for k,s in fam.items():
    if len(s)>=8 and st.mean(x["n2"] for x in s)>0: best.append((k,len(s),st.mean(x["n2"] for x in s)))
print(best)
