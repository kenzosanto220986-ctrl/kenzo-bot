"""Deploy FlashArbV2 + FlashLiquidator to Base from the bot wallet. The key is loaded in-process and never printed.
   python deploy.py          -> estimate only
   python deploy.py --send   -> deploy (aborts if total estimate > $3)"""
import json, os, sys, time, requests
from eth_account import Account
from eth_abi import encode
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
RPC = "https://mainnet.base.org"
RECEIVER = "0xd7027521013aA8bE4d8c822AB16d0Ae03605e07f"
MORPHO = "0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb"; BALANCER = "0xBA12222222228d8Ba445958a75a0704d566BF2C8"
AAVE = "0xA238Dd80C259a72e81d7e4664a9801593F98d1c5"; V4_PM = "0x498581fF718922c3f8e6A244956aF099B2652b2b"; WETH = "0x4200000000000000000000000000000000000006"
GPO = "0x420000000000000000000000000000000000000F"
def rpc(m, p):
    r = requests.post(RPC, json={"jsonrpc": "2.0", "id": 1, "method": m, "params": p}, timeout=20).json()
    if "error" in r: raise RuntimeError(f"{m}: {r['error']}")
    return r["result"]
def art(name):
    j = json.load(open(f"{ROOT}/contracts/out/{name}.sol/{name}.json")); return j["bytecode"]["object"]
W = json.load(open(f"{ROOT}/secrets/arb_bot_wallet.json"))
acct = Account.from_key(W["private_key"]); del W
assert acct.address == "0x43c15F28D0648772818f6E9F4A020cABCc245dDe", "wrong key"
C = [("FlashArbV2", art("FlashArbV2") + encode(["address"] * 5, [RECEIVER, MORPHO, BALANCER, V4_PM, WETH]).hex()),
     ("FlashLiquidator", art("FlashLiquidator") + encode(["address"] * 6, [RECEIVER, MORPHO, BALANCER, AAVE, V4_PM, WETH]).hex())]
eth_usd = 0
try: eth_usd = float(requests.get("https://api.coinbase.com/v2/prices/ETH-USD/spot", timeout=10).json()["data"]["amount"])
except Exception: eth_usd = 3500.0
base = int(rpc("eth_getBlockByNumber", ["latest", False])["baseFeePerGas"], 16)
prio = max(int(rpc("eth_maxPriorityFeePerGas", []), 16), 1_000_000)   # >= 0.001 gwei
maxfee = base * 2 + prio
nonce = int(rpc("eth_getTransactionCount", [acct.address, "pending"]), 16)
bal = int(rpc("eth_getBalance", [acct.address, "latest"]), 16)
plan, total = [], 0.0
for i, (n, code) in enumerate(C):
    gas = int(rpc("eth_estimateGas", [{"from": acct.address, "data": code}]), 16)
    gl = int(gas * 1.2)
    tx = dict(type=2, chainId=8453, nonce=nonce + i, to=None, value=0, data=code, gas=gl, maxFeePerGas=maxfee, maxPriorityFeePerGas=prio)
    raw = acct.sign_transaction({**tx, "to": b""} if False else {k: v for k, v in tx.items() if k != "to"}).raw_transaction
    l1 = int(rpc("eth_call", [{"to": GPO, "data": "0x49948e0e" + encode(["bytes"], [bytes(raw)]).hex()}, "latest"]), 16)  # getL1Fee(bytes)
    worst = gl * maxfee + l1; likely = gas * (base + prio) + l1
    total += worst / 1e18 * eth_usd
    plan.append((n, tx, gas, likely, worst))
    print(f"{n}: est gas {gas:,}, likely ${likely/1e18*eth_usd:.4f}, worst ${worst/1e18*eth_usd:.4f}")
print(f"base fee {base/1e9:.4f} gwei, prio {prio/1e9:.4f} gwei, ETH ${eth_usd:.0f}, wallet {bal/1e18:.5f} ETH, worst-case total ${total:.3f}")
if total > 3.0: sys.exit("ABORT: estimate over $3")
if "--send" not in sys.argv: sys.exit(0)
out = {}
for n, tx, gas, _, _ in plan:
    signed = acct.sign_transaction({k: v for k, v in tx.items() if k != "to"})
    h = rpc("eth_sendRawTransaction", ["0x" + bytes(signed.raw_transaction).hex()])
    print(f"{n}: sent {h}", flush=True)
    for _ in range(90):
        rc = rpc("eth_getTransactionReceipt", [h])
        if rc: break
        time.sleep(1)
    assert rc and rc["status"] == "0x1", f"{n} failed: {rc}"
    fee = int(rc["gasUsed"], 16) * int(rc["effectiveGasPrice"], 16) + int(rc.get("l1Fee", "0x0"), 16)
    out[n] = dict(address=rc["contractAddress"], tx=h, block=int(rc["blockNumber"], 16), gas_used=int(rc["gasUsed"], 16), fee_eth=fee / 1e18, fee_usd=round(fee / 1e18 * eth_usd, 4))
    print(f"{n}: deployed at {rc['contractAddress']} fee ${fee/1e18*eth_usd:.4f}", flush=True)
json.dump(dict(out, receiver=RECEIVER, owner=acct.address, chain=8453, at=time.strftime("%Y-%m-%d %H:%M:%S %Z")), open(f"{ROOT}/deploy/deployments.json", "w"), indent=1)
print("saved deploy/deployments.json")
