"""Enrich the 73 bot txs: decode route, replay the exact calldata at the blocks before inclusion (read-only eth_simulateV1),
find competing swaps on the same pools in the inclusion block. Signs/sends nothing."""
import json, sys, time, itertools, concurrent.futures as cf, requests
from eth_abi import decode
from eth_utils import keccak
W="0x43c15F28D0648772818f6E9F4A020cABCc245dDe"; ARB="0x04bc8f6e0f2e7d7eddcb61dc67af5cf69bce0781"
URLS=["https://base-rpc.publicnode.com","https://mainnet.base.org","https://base.drpc.org"]
rr=itertools.count(); S=requests.Session()
def rpc(m,p,tries=6):
    err=None
    for i in range(tries):
        u=URLS[next(rr)%len(URLS)]
        try:
            r=S.post(u,json={"jsonrpc":"2.0","id":1,"method":m,"params":p},timeout=25).json()
            if "error" in r: err=r["error"]; time.sleep(0.4); continue
            return r["result"]
        except Exception as e: err=str(e); time.sleep(0.4)
    return {"__err":str(err)[:150]}
U=json.load(open("../data2/universe.json")); POOL={p["pool"].lower():p for p in U["pools"]}; TOK={k.lower():v for k,v in U["tokens"].items()}
T_ARB="0x"+keccak(text="Arb(address,uint256,uint256,uint8,uint256)").hex()
HOP="(uint8,address,address,address,uint24,int24,address)"
SEL=keccak(text=f"execute(uint8,address,uint256,{HOP}[],uint256)")[:4].hex()
KIND={0:"V2",1:"V3",2:"Solidly",3:"V4"}
txs=json.load(open("txs.json"))
SWAP_T=set("0x"+keccak(text=s).hex() for s in ["Swap(address,address,int256,int256,uint160,uint128,int24)","Swap(address,address,int256,int256,uint160,uint128,int24,uint128,uint128)","Swap(address,uint256,uint256,uint256,uint256,address)","Swap(address,address,uint256,uint256,uint256,uint256)","Swap(address,address,int256,int256,uint160,uint128,int24,uint24,uint24)"])
def sim(data,block):
    call={"from":W,"to":ARB,"data":data,"gas":hex(3_000_000)}
    r=rpc("eth_simulateV1",[{"blockStateCalls":[{"calls":[call]}],"validation":False},hex(block)])
    if isinstance(r,dict): return dict(err=r["__err"])
    c=r[0]["calls"][0]; ok=c.get("status")=="0x1"; prof=None
    for lg in c.get("logs",[]):
        if lg["topics"][0]==T_ARB: prof=decode(["uint256","uint256","uint8","uint256"],bytes.fromhex(lg["data"][2:]))[1]
    return dict(ok=ok,profit=prof,gas=int(c.get("gasUsed","0x0"),16),ret=(c.get("returnData") or "")[:10] if not ok else "")
def one(t):
    inp=t["input"]; assert inp[2:10]==SEL
    lender,token,amount,hops,minp=decode(["uint8","address",  "uint256",f"{HOP}[]","uint256"],bytes.fromhex(inp[10:]))
    tk=TOK.get(token.lower(),["?",18]); 
    pools=[]
    for h in hops:
        p=POOL.get(h[1].lower()) or POOL.get(h[1].lower())
        pools.append(dict(kind=KIND[h[0]],addr=h[1],label=(p or {}).get("label","?"),hits=(p or {}).get("hits"),tin=TOK.get(h[2].lower(),["?"])[0],tout=TOK.get(h[3].lower(),["?"])[0],fee=h[4]))
    B=t["block"]; d=dict(t); d.pop("input")
    d.update(lender=lender,token=tk[0],amount=amount/10**tk[1],minProfit=minp/10**tk[1],nhops=len(hops),pools=pools)
    # replay at states before/after inclusion: state at end of block b means tx would be in block b+1
    d["sims"]={str(B-k):sim(inp,B-k) for k in range(1,7)}
    d["sims"][str(B)]=sim(inp,B)
    # competing swaps on the route pools in the inclusion block
    addrs=[h[1] for h in hops if h[0]!=3]
    comp=[]
    if addrs:
        lg=rpc("eth_getLogs",[{"fromBlock":hex(B),"toBlock":hex(B),"address":addrs}])
        if isinstance(lg,list):
            seen={}
            for l in lg:
                if l["topics"][0] in SWAP_T:
                    ti=int(l["transactionIndex"],16)
                    if l["transactionHash"]!=t["hash"]: seen.setdefault(l["transactionHash"],(ti,set()))[1].add(l["address"].lower())
            for h,(ti,ps) in seen.items():
                tx=rpc("eth_getTransactionByHash",[h]); 
                comp.append(dict(hash=h,index=ti,before_us=ti<t["index"],frm=tx.get("from"),to=tx.get("to"),prio=int(tx.get("maxPriorityFeePerGas","0x0"),16),pools=len(ps)))
    d["competitors"]=comp
    if t["status"]==1:
        rc=rpc("eth_getTransactionReceipt",[t["hash"]])
        for l in rc["logs"]:
            if l["topics"][0]==T_ARB: d["profit_token_units"]=decode(["uint256","uint256","uint8","uint256"],bytes.fromhex(l["data"][2:]))[1]/10**tk[1]
    return d
with cf.ThreadPoolExecutor(4) as ex: out=list(ex.map(one,txs))
json.dump(out,open("enriched.json","w"),indent=0); print("done",len(out))
