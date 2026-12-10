import csv, collections, statistics as st, json
R=list(csv.DictReader(open("../engine/data/sims.csv")))
f=lambda x:float(x) if x not in ("",None) else 0.0
allrows=[]
for r in R:
    toks,_,pools=r["cycle"].partition(" | ")
    allrows.append(dict(ts=r["ts_utc"],cycle=r["cycle"],fam=toks,ok=r["sim_ok"]=="1",net=f(r["net_usd"]),gross=f(r["sim_profit_usd"]),cost=f(r["tx_cost_usd"]),p2=int(r["plus2_ok"]),n2=f(r["plus2_net_usd"]),loan=f(r["loan_usd"])))
cand=[x for x in allrows if x["ok"] and x["net"]>0.001]
G=sum(x["p2"] for x in cand)/len(cand); print("global p2",round(G,3),"n",len(cand))
def gate(hist, x, prior_w=8, min_n_cycle=6, min_n_fam=12, min_ev=0.002, min_p=0.35):
    for key,minn in (("cycle",min_n_cycle),("fam",min_n_fam)):
        h=hist[key][x[key]]; n=h[0]
        if n>=minn:
            p=(h[1]+G*prior_w)/(n+prior_w)
            ev=p*x["net"]-(1-p)*x["cost"]
            return (p>=min_p and ev>=min_ev), p, ev, key, n
    return False,0,0,"unknown",0
for params in [dict(),dict(min_ev=0.001,min_p=0.3),dict(min_ev=0.003,min_p=0.4),dict(prior_w=4),dict(min_n_cycle=10,min_n_fam=20)]:
    cut=int(len(cand)*0.5); hist={"cycle":collections.defaultdict(lambda:[0,0]),"fam":collections.defaultdict(lambda:[0,0])}
    passed=[]; 
    for i,x in enumerate(cand):
        ok,p,ev,key,n=gate(hist,x,**params)
        if ok and i>=cut: passed.append(x)
        for k in ("cycle","fam"): h=hist[k][x[k]]; h[0]+=1; h[1]+=x["p2"]   # online learning from every candidate's +2 outcome
    test=cand[cut:]
    print(params,"| test candidates",len(test),"mean n2 all %+.4f"%st.mean(x["n2"] for x in test),"| gate passes",len(passed),
          "mean n2 %+.4f total %+.3f"%(st.mean(x["n2"] for x in passed),sum(x["n2"] for x in passed)) if passed else "none")
print("--- looser")
for params in [dict(prior_w=2,min_ev=0.0,min_p=0.2),dict(prior_w=1,min_ev=0.0,min_p=0.1,min_n_cycle=5,min_n_fam=8),dict(prior_w=0.01,min_ev=-1,min_p=0.5,min_n_cycle=5,min_n_fam=8)]:
    cut=int(len(cand)*0.5); hist={"cycle":collections.defaultdict(lambda:[0,0]),"fam":collections.defaultdict(lambda:[0,0])}
    passed=[]
    for i,x in enumerate(cand):
        ok,p,ev,key,n=gate(hist,x,**params)
        if ok and i>=cut: passed.append(x)
        for k in ("cycle","fam"): h=hist[k][x[k]]; h[0]+=1; h[1]+=x["p2"]
    print(params,len(passed),("mean n2 %+.4f total %+.3f wins %d"%(st.mean(x["n2"] for x in passed),sum(x["n2"] for x in passed),sum(x["p2"] for x in passed))) if passed else "none")
