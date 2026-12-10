"""Build the borrower set from on-chain events (Morpho Blue, Aave V3, Moonwell) — no GraphQL.
Every event that touches a position (borrow, repay, collateral in/out, liquidation) adds the account;
the tracker then keeps only accounts with live debt. Resumable via data/liq/borrowers.json."""
import json, os, sys, time
H = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, H)
import liq_config as C
from rpc import Rpc, topic
META = json.load(open(os.path.join(H, "meta_base.json")))
MW_ALL = sorted(META["mw"].keys())
M = {  # topic0 -> (protocol, where the account is: ("t",i) topic index or ("d",i) data word)
    topic("Borrow(bytes32,address,address,address,uint256,uint256)"): ("morpho", ("t", 2)),
    topic("Repay(bytes32,address,address,uint256,uint256)"): ("morpho", ("t", 3)),
    topic("SupplyCollateral(bytes32,address,address,uint256)"): ("morpho", ("t", 3)),
    topic("WithdrawCollateral(bytes32,address,address,address,uint256)"): ("morpho", ("t", 2)),
    topic("Liquidate(bytes32,address,address,uint256,uint256,uint256,uint256,uint256)"): ("morpho", ("t", 3)),
    topic("Borrow(address,address,address,uint256,uint8,uint256,uint16)"): ("aave", ("t", 2)),
    topic("Repay(address,address,address,uint256,bool)"): ("aave", ("t", 2)),
    topic("Supply(address,address,address,uint256,uint16)"): ("aave", ("t", 2)),
    topic("Withdraw(address,address,address,uint256)"): ("aave", ("t", 2)),
    topic("LiquidationCall(address,address,address,uint256,uint256,address,bool)"): ("aave", ("t", 3)),
    topic("Borrow(address,uint256,uint256,uint256)"): ("moonwell", ("d", 0)),
    topic("RepayBorrow(address,address,uint256,uint256,uint256)"): ("moonwell", ("d", 1)),
    topic("LiquidateBorrow(address,address,uint256,address,uint256)"): ("moonwell", ("d", 1)),
    topic("Mint(address,uint256,uint256)"): ("moonwell", ("d", 0)),
    topic("Redeem(address,uint256,uint256)"): ("moonwell", ("d", 0)),
}
TOPICS = {"morpho": [t for t, v in M.items() if v[0] == "morpho"], "aave": [t for t, v in M.items() if v[0] == "aave"],
          "moonwell": [t for t, v in M.items() if v[0] == "moonwell"]}
GROUPS = [("morpho", [C.MORPHO]), ("aave", [C.AAVE_POOL])] + [("moonwell", MW_ALL[i:i + 10]) for i in range(0, len(MW_ALL), 10)]
D = os.path.join(H, "..", "..", C.DATA_DIR); os.makedirs(D, exist_ok=True)
FN = os.path.join(D, "borrowers.json")

def load():
    if os.path.exists(FN): return json.load(open(FN))
    return {"cursor": C.BACKFILL_FROM_BLOCK, "morpho": {}, "aave": [], "moonwell": [], "logs": 0}

def account(l):
    proto, (kind, i) = M[l["topics"][0]]
    if kind == "t": return proto, "0x" + l["topics"][i][-40:]
    return proto, "0x" + l["data"][2 + 64 * i + 24: 2 + 64 * (i + 1)]

def apply(st, logs):
    aave, moon = set(st["aave"]), set(st["moonwell"])
    for l in logs:
        if not l["topics"] or l["topics"][0] not in M: continue
        proto, acct = account(l)
        if proto == "morpho":
            lst = st["morpho"].setdefault(l["topics"][1], [])
            if acct not in lst: lst.append(acct)
        elif proto == "aave": aave.add(acct)
        else: moon.add(acct)
    st["aave"], st["moonwell"] = sorted(aave), sorted(moon); st["logs"] += len(logs)

def fetch(rpc, a, b):
    out = []
    for proto, addrs in GROUPS:
        out += get(rpc, a, b, addrs, [TOPICS[proto]])
    return out

def get(rpc, a, b, addrs, topics):
    try: return rpc.logs(a, b, addrs, topics)
    except RuntimeError:
        if b - a < 1000: raise
        m = (a + b) // 2
        return get(rpc, a, m, addrs, topics) + get(rpc, m + 1, b, addrs, topics)

def update(rpc, st, to_block, verbose=False):
    n = st["cursor"]; t0 = time.time(); k = 0
    while n <= to_block:
        e = min(n + C.BACKFILL_STEP - 1, to_block)
        apply(st, fetch(rpc, n, e)); n = e + 1; st["cursor"] = n; k += 1
        if k % 20 == 0:
            json.dump(st, open(FN, "w"))
            if verbose: print(f"backfill {n:,}/{to_block:,} morpho_mkts={len(st['morpho'])} aave={len(st['aave'])} moonwell={len(st['moonwell'])} logs={st['logs']} {time.time()-t0:.0f}s", flush=True)
    json.dump(st, open(FN, "w"))
    return st

def summary(st):
    return {"morpho_markets": len(st["morpho"]), "morpho_accounts": sum(len(v) for v in st["morpho"].values()),
            "aave_accounts": len(st["aave"]), "moonwell_accounts": len(st["moonwell"]), "cursor": st["cursor"], "logs": st["logs"]}

if __name__ == "__main__":
    rpc = Rpc(C.HTTP_URLS, 0.25)
    st = load(); head = rpc.block()
    update(rpc, st, head, verbose=True)
    print("done", summary(st), flush=True)
