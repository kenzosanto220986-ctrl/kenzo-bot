"""Collect every tx the bot wallet sent to FlashArbV2 (by nonce, via archive eth_getTransactionCount bisection). Read-only."""
import requests, json, sys, time, itertools
W="0x43c15F28D0648772818f6E9F4A020cABCc245dDe"; ARB="0x04bc8f6e0f2e7d7eddcb61dc67af5cf69bce0781"
URLS=["https://mainnet.base.org","https://base-rpc.publicnode.com","https://base.drpc.org"]
S=requests.Session(); rr=itertools.count()
def rpc(m,p,tries=6):
    err=None
    for i in range(tries):
        u=URLS[next(rr)%len(URLS)]
        try:
            r=S.post(u,json={"jsonrpc":"2.0","id":1,"method":m,"params":p},timeout=20).json()
            if "error" in r: err=r["error"]; time.sleep(0.3); continue
            return r["result"]
        except Exception as e: err=str(e); time.sleep(0.3)
    raise RuntimeError(f"{m} {err}")
head=int(rpc("eth_blockNumber",[]),16)
cnt=lambda b:int(rpc("eth_getTransactionCount",[W,hex(b)]),16)
total=cnt(head); print("head",head,"nonce",total)
lo0=68583000
print("nonce at lo0", cnt(lo0))
out=[]; lo=lo0
for n in range(3,total):
    a,b=lo,head
    while a<b:
        m=(a+b)//2
        if cnt(m)>n: b=m
        else: a=m+1
    blk=rpc("eth_getBlockByNumber",[hex(a),True])
    tx=[t for t in blk["transactions"] if t["from"].lower()==W.lower() and int(t["nonce"],16)==n]
    if not tx: print("missing",n,a); continue
    t=tx[0]; lo=a
    rc=rpc("eth_getTransactionReceipt",[t["hash"]])
    out.append(dict(nonce=n,block=a,ts=int(blk["timestamp"],16),index=int(t["transactionIndex"],16),hash=t["hash"],to=t["to"],input=t["input"],
        maxFee=int(t["maxFeePerGas"],16),maxPrio=int(t["maxPriorityFeePerGas"],16),gasLimit=int(t["gas"],16),
        status=int(rc["status"],16),gasUsed=int(rc["gasUsed"],16),effPrice=int(rc["effectiveGasPrice"],16),l1Fee=int(rc.get("l1Fee","0x0"),16),
        baseFee=int(blk["baseFeePerGas"],16),logs=len(rc["logs"]),ntx=len(blk["transactions"]),gasTarget=int(blk["gasLimit"],16)))
    print(n,a,out[-1]["status"],out[-1]["hash"][:12],flush=True)
json.dump(out,open("txs.json","w"))
print("saved",len(out))
