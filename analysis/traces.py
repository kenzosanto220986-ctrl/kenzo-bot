import requests,json,time
from eth_abi import decode
from eth_utils import keccak
D=json.load(open("enriched.json")); NP=keccak(text="NotProfitable(uint256,uint256)")[:4].hex()
out={}
for d in D:
    if d["status"]!=0: continue
    for i in range(5):
        try:
            x=requests.post("https://base.drpc.org",json={"jsonrpc":"2.0","id":1,"method":"debug_traceTransaction","params":[d["hash"],{"tracer":"callTracer"}]},timeout=40).json()
        except Exception as e: x={"error":str(e)}
        if "result" in x: break
        time.sleep(1.5)
    if "result" not in x: out[d["hash"]]=dict(err=str(x)[:100]); continue
    r=x["result"]; o=r.get("output","0x"); info=dict(error=r.get("error"),gasUsed=int(r["gasUsed"],16))
    if o[2:10]==NP:
        bal,req=decode(["uint256","uint256"],bytes.fromhex(o[10:])); info.update(kind="NotProfitable",balanceAfter=bal,required=req)
    else: info["kind"]=o[:10]; info["out"]=o[:200]
    # find deepest failing call
    def deepest(c):
        for s in c.get("calls",[]):
            if s.get("error"): return deepest(s)
        return c
    f=deepest(r); info["fail_to"]=f.get("to"); info["fail_err"]=f.get("error"); info["fail_out"]=(f.get("output") or "")[:74]
    out[d["hash"]]=info
json.dump(out,open("traces.json","w"),indent=0); print(len(out))
import collections; print(collections.Counter(v.get("kind") for v in out.values()))
