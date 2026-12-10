import requests, json, sys
W="0x43c15F28D0648772818f6E9F4A020cABCc245dDe"
def rpc(u,m,p):
    r=requests.post(u,json={"jsonrpc":"2.0","id":1,"method":m,"params":p},timeout=15).json()
    return r.get("result"), r.get("error")
for u in ["https://mainnet.base.org","https://base-rpc.publicnode.com","https://base.drpc.org","https://1rpc.io/base"]:
    h,_=rpc(u,"eth_blockNumber",[]); h=int(h,16)
    for back in (0,20000,60000,100000):
        r,e=rpc(u,"eth_getTransactionCount",[W,hex(h-back)])
        print(u, back, r and int(r,16), (e or {}).get("message","")[:60])
