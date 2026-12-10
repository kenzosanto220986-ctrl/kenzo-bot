"""
Re-check the scanner's 'profitable' gaps by running the REAL FlashArbV2 code
(Morpho 0%-fee loan + the exact route) inside eth_call on a Base node, at the
exact block the scanner flagged. eth_call = simulation only; nothing is sent.
(Foundry forks can't run these: tokenized-stock tokens on Base are native
'0xef' contracts that only the Base node itself can execute.)
"""
import csv, json, os, sys
sys.path.insert(0, os.path.dirname(__file__))
from chain import *
H = os.path.dirname(__file__)
BOT = "0x000000000000000000000000000000000000b0b0"
SIM = "0x0000000000000000000000000000000000005151"
BOT_CODE = open(os.path.join(H, "flasharbv2_runtime_owner5151.hex")).read().strip()
SIM_CODE = open(os.path.join(H, "simulator_runtime.hex")).read().strip()
RPC = Rpc(["https://base-rpc.publicnode.com", "https://gateway.tenderly.co/public/base"])
HOP = "(uint8,address,address,address,uint24,int24,address)"

def simulate(hops, token, amount, block, gas_price=None):
    """gas_price=None -> use the block's base fee + 0.001 gwei tip (a realistic tx); 0 -> like a plain eth_call."""
    if gas_price is None:
        gas_price = int(RPC.call("eth_getBlockByNumber", [block, False])["baseFeePerGas"], 16) + 1_000_000
    data = sel(f"sim(address,uint8,address,uint256,{HOP}[])") + encode(["address", "uint8", "address", "uint256", f"{HOP}[]"], [BOT, 0, token, amount, hops])
    r = RPC.call("eth_call", [{"from": FROM, "to": SIM, "data": "0x" + data.hex(), "gas": hex(16_000_000), "gasPrice": hex(gas_price)},
                              block, {BOT: {"code": BOT_CODE}, SIM: {"code": SIM_CODE}, FROM: {"balance": hex(10**26)}}])
    ok, profit, gas, reason = decode(["bool", "uint256", "uint256", "bytes"], bytes.fromhex(r[2:]))
    return ok, profit, gas, reason

def why(reason):
    if reason[:4] == sel("NotProfitable(uint256,uint256)"):
        a, b = decode(["uint256", "uint256"], reason[4:]); return f"NotProfitable (short by {b - a})"
    if reason[:4] == bytes.fromhex("08c379a0"):
        try: return "revert: " + decode(["string"], reason[4:])[0]
        except Exception: pass
    return "revert 0x" + reason[:36].hex()

if __name__ == "__main__":
    N = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    rows = [r for r in csv.DictReader(open(os.path.join(ROOT, "data2/gaps.csv"))) if r["profitable_after_gas"] == "1"]
    best = {}
    for r in rows:
        if r["route"] not in best or float(r["net_usd"]) > float(best[r["route"]]["net_usd"]): best[r["route"]] = r
    pick = sorted(best.values(), key=lambda r: -float(r["net_usd"]))[:N]
    evals = {r["block"]: float(r["eth_usd"]) for r in csv.DictReader(open(os.path.join(ROOT, "data2/evals.csv")))}
    out = []
    for r in pick:
        hops = [tuple(h) for h in json.loads(r["hops_json"])]
        token = hops[0][2] if hops[0][2] != ZERO else to_checksum_address(WETH)
        weth = token.lower() == WETH.lower(); px = evals.get(r["block"], 1480.0) if weth else 1.0
        amt = int(float(r["best_size_usd"]) / px * (10 ** 18 if weth else 10 ** 6))
        try:
            ok, profit, gas, reason = simulate(hops, token, amt, hex(int(r["block"])))
            res = dict(block=int(r["block"]), route=r["route"], size_usd=float(r["best_size_usd"]), scanner_net_usd=float(r["net_usd"]),
                       sim_ok=ok, sim_profit_usd=profit / (10 ** 18 if weth else 10 ** 6) * px if ok else 0.0, sim_gas=gas,
                       sim_note="executed" if ok else why(reason))
            ok0, p0, _, _ = simulate(hops, token, amt, hex(int(r["block"])), gas_price=0)
            res["profit_if_gasprice_0_usd"] = p0 / (10 ** 18 if weth else 10 ** 6) * px if ok0 else 0.0
            # also: is it still there 5 blocks (~1 s) later?
            ok5, p5, _, _ = simulate(hops, token, amt, hex(int(r["block"]) + 5))
            res["still_profitable_5_blocks_later"] = bool(ok5)
        except Exception as e:
            res = dict(block=r["block"], route=r["route"], error=str(e)[:200])
        out.append(res); print(json.dumps(res), flush=True)
    json.dump(out, open(os.path.join(ROOT, "data2/replay_results.json"), "w"), indent=1)
