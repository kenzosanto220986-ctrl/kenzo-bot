"""End-to-end check of tracker -> plan -> exact calldata -> eth_simulateV1 at the block before real liquidations."""
import sys, json
import os; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import liq_config as C
import rpc as R0
from routes import Routes, HUBS
from tracker import Prices, Morpho, Aave, Moonwell
from sim import Simulator
class AtBlock(R0.Rpc):
    blk = "latest"
    def eth_call(self, to, data, block="latest", overrides=None, frm=None, gas=None):
        return super().eth_call(to, data, hex(self.blk) if block == "latest" and self.blk != "latest" else block, overrides, frm, gas)
rpc = AtBlock(C.HTTP_URLS, 0.12); P = Prices(); log = lambda m: None
Rt = Routes(rpc, P, log); A = Aave(rpc, P, Rt, log); A.load(); W = Moonwell(rpc, P, Rt, log); W.load()
M = Morpho(rpc, P, Rt, log)
MID = None
st = json.load(open(__import__("os").path.join(__import__("os").path.dirname(__import__("os").path.abspath(__file__)), "../../data/liq/borrowers.json")))
for k in st["morpho"]:
    if k.startswith("0x9103c3b4"): MID = k
M.load_markets([MID])
colls = {m["coll"] for m in M.markets.values()} | set(A.reserves) | {v["underlying"] for v in W.mk.values()}
Rt.discover(colls, colls | set(HUBS)); Rt.refresh_depth()
S = Simulator(rpc, R0.Rpc(C.SIM_URLS, 0.1), P, Rt)
def run(name, blk, proto, acct):
    rpc.blk = blk
    if proto == "morpho":
        M.pos = {}; M.refresh_positions([(MID, acct.lower())]); M.refresh_markets(); c = [x for x in M.scan() if x["acct"] == acct.lower()][0]; pl = M.plan(c)
    elif proto == "aave":
        A.refresh_prices(); A.data = {}; A.refresh([acct.lower()]); c = A.scan()[0]; pl = A.plan(c)
    else:
        W.refresh_prices(); W.liq = {}; W.snap = {}; W.refresh([acct.lower()]); W.refresh_snapshots([acct.lower()]); c = W.scan()[0]; pl = W.plan(c)
    print(f"{name}: block {blk} hf {c['hf']:.4f} debt ${c['debt_usd']:,.0f}", end=" | ")
    if pl[0] is None: print("SKIP", pl[1]); return
    S.t_fee = 1e18; S.basefee = 10**10; S.l1_per_byte_usd = 0
    r = S.run(pl[0], 0, 0, hex(blk))
    print(f"route {pl[0]['route']} est bonus ${pl[0]['bonus_usd']:.2f} -> sim ok={r['ok']} {r['err']} profit ${r.get('profit_usd',0):.2f} gas {r['gas']:,}")
run("Morpho cbBTC/USDC", 65502080, "morpho", "0xB2AbFDbE20d3e26D9BaB82e89cd7798c5a9eF5BF")
run("Aave", 66428978, "aave", "0x4df374b07f62575dBC54F3B2C6D778a0802649f4")
run("Moonwell mcbBTC", 57520458, "moonwell", "0x9aB538c106c9aC3398C91c0bf72DeD19791A5028")
run("Moonwell mWETH(no cash)", 66648460, "moonwell", "0x609e8b1DE45ccE50784D401810900d5EE3c32e54")
