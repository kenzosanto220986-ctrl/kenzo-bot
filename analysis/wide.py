import json, itertools, requests, time, concurrent.futures as cf
W="0x43c15F28D0648772818f6E9F4A020cABCc245dDe"; ARB="0x04bc8f6e0f2e7d7eddcb61dc67af5cf69bce0781"
URLS=["https://base-rpc.publicnode.com","https://mainnet.base.org"]
rr=itertools.count(); S=requests.Session()
txs={t["hash"]:t for t in json.load(open("txs.json"))}
def sim(inp,block):
    for i in range(5):
        u=URLS[next(rr)%2]
        try:
            r=S.post(u,json={"jsonrpc":"2.0","id":1,"method":"eth_simulateV1","params":[{"blockStateCalls":[{"calls":[{"from":W,"to":ARB,"data":inp,"gas":hex(3000000)}]}],"validation":False},hex(block)]},timeout=25).json()
            if "error" in r: time.sleep(.3); continue
            return r["result"][0]["calls"][0]["status"]=="0x1"
        except Exception: time.sleep(.3)
    return None
def one(h):
    t=txs[h]; B=t["block"]
    return h,{k:sim(t["input"],B-k) for k in range(1,31)}
with cf.ThreadPoolExecutor(6) as ex: res=dict(ex.map(one,list(txs)))
json.dump(res,open("wide.json","w")); print("ok")
