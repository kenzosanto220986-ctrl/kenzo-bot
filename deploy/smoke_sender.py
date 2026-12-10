"""One-off smoke test of the live sender path (run on the box BEFORE Render goes live). Key loaded in-process, never printed.
1) an unprofitable arb execute -> must be skipped by the pre-send simulation (no tx)
2) sweep(USDC) on FlashArbV2 with 0 balance -> a real ~$0.003 tx through sign/send/receipt"""
import json, os, sys, time
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
os.environ["LIVE"] = "1"
os.environ["ARB_BOT_PK"] = json.load(open(f"{ROOT}/secrets/arb_bot_wallet.json"))["private_key"]
sys.path[:0] = [f"{ROOT}/engine", f"{ROOT}/scanner2"]
import tempfile
from live import sender as S
S.D = tempfile.mkdtemp(prefix="smoke-")          # keep smoke ledger out of engine/data
s = S.get(print)
assert "ARB_BOT_PK" not in os.environ
print("ready:", s.ready, s.why_not)
s.register("arbitrage", 3.0, 0.05, 0.30, 0.05)
from eth_abi import encode
from eth_utils import keccak
HOP = "(uint8,address,address,address,uint24,int24,address)"
USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"; WETH = "0x4200000000000000000000000000000000000006"
P1 = "0xd0b53D9277642d899DF5C87A3966A349A798F224"; P2 = "0x6c561B446416E1A00E8E93E221854d6eA4171372"   # Uniswap V3 WETH/USDC 0.05% / 0.3%
data = keccak(text=f"execute(uint8,address,uint256,{HOP}[],uint256)")[:4] + encode(["uint8", "address", "uint256", f"{HOP}[]", "uint256"],
       [0, USDC, 10 * 10**6, [(1, P1, USDC, WETH, 0, 0, "0x" + "00" * 20), (1, P2, WETH, USDC, 0, 0, "0x" + "00" * 20)], 0])
h = s.try_send("arbitrage", data, 400_000, 0.05, lambda logs: (0.0, USDC), label="smoke: unprofitable round trip", size_usd=10)
print("1) unprofitable execute ->", "SENT (unexpected!)" if h else "skipped as expected")
h = s.try_send("arbitrage", S.SWEEP_SEL + encode(["address"], [USDC]), 80_000, 0.0, None, label="smoke: sweep USDC (0 balance)", kind="sweep", profit_token=USDC, gas_cap=200_000)
print("2) sweep ->", h)
for _ in range(60):
    if not s.inflight: break
    time.sleep(1)
print(open(os.path.join(S.D, "live_trades.csv")).read())
