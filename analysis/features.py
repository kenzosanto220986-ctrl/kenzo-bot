import json, datetime, collections, statistics as st
from zoneinfo import ZoneInfo
from eth_abi import decode
from eth_utils import keccak
A=ZoneInfo("Europe/Athens")
D=json.load(open("enriched.json")); T=json.load(open("traces.json"))
ETH=1470.0
import requests
# actual per-tx ETH price is within ~2% all day; use 1470
def tokusd(sym,units): return units if sym in("USDC","USDT") else units*ETH if sym=="WETH" else units
rows=[]
for d in D:
    tok=d["token"]; B=d["block"]
    cost=(d["gasUsed"]*d["effPrice"]+d["l1Fee"])/1e18*ETH
    tip_cost=d["gasUsed"]*min(d["maxPrio"],d["effPrice"]-d["baseFee"] if d["effPrice"]>d["baseFee"] else 0)/1e18*ETH
    sims={int(k):v for k,v in d["sims"].items()}
    run=[]  # ok pattern for B-1..B-6
    pat="".join("o" if sims[B-k].get("ok") else "." for k in range(1,7))
    def prof(s):
        p=s.get("profit"); 
        if not p: return 0.0
        return tokusd(tok,p/10**(6 if tok=="USDC" else 18))
    simmax=max([prof(sims[B-k]) for k in range(1,7) if sims[B-k].get("ok")] or [0])
    first_ok=[k for k in range(1,7) if sims[B-k].get("ok")]
    r=dict(nonce=d["nonce"],B=B,time=datetime.datetime.fromtimestamp(d["ts"],A).strftime("%H:%M"),hour=datetime.datetime.fromtimestamp(d["ts"],A).hour,win=d["status"],
           token=tok,hops=d["nhops"],amount_usd=tokusd(tok,d["amount"]),tip=d["maxPrio"]/1e9,base=d["baseFee"]/1e9,cost=cost,tipcost=tip_cost,
           idx=d["index"],ntx=d["ntx"],pat=pat,gap_closed_k=(min(first_ok) if first_ok else None),simmax=simmax,
           comp_before=sum(c["before_us"] for c in d["competitors"]),comp_after=sum(not c["before_us"] for c in d["competitors"]),
           route=">".join(p["tin"] for p in d["pools"])+">"+d["pools"][-1]["tout"],kinds="+".join(p["kind"] for p in d["pools"]),
           labels=[p["label"] for p in d["pools"]],addrs=[p["addr"].lower() for p in d["pools"]],hits=[p["hits"] for p in d["pools"]],hash=d["hash"],gas=d["gasUsed"],
           minprofit_usd=tokusd(tok,d["minProfit"]),comp=d["competitors"])
    if d["status"]==1: r["profit"]=tokusd(tok,d.get("profit_token_units",0)); r["net"]=r["profit"]-cost
    else:
        r["profit"]=0; r["net"]=-cost; t=T[d["hash"]]; r["reason"]=t.get("kind"); r["short_usd"]=tokusd(tok,(t.get("required",0)-t.get("balanceAfter",0))/10**(6 if tok=="USDC" else 18)) if t.get("kind")=="NotProfitable" else None
        r["err"]=t.get("reason","")
    rows.append(r)
json.dump(rows,open("features.json","w"),indent=0)
