"""Shared read-only RPC helpers for scanner v2 (Base)."""
import json, os, time, random, itertools, requests
from eth_abi import encode, decode
from eth_utils import keccak, to_checksum_address

HERE = os.path.dirname(__file__)
ROOT = os.path.join(HERE, "..")
QH_ADDR = "0x00000000000000000000000000000000000a4b17"  # fake address for state override only
QH_CODE = json.load(open(os.path.join(ROOT, "contracts/out/QuoteHelper.sol/QuoteHelper.json")))["deployedBytecode"]["object"]
MC3 = "0xcA11bde05977b3631167028862bE2a173976CA11"
WETH = "0x4200000000000000000000000000000000000006"
USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
ZERO = "0x0000000000000000000000000000000000000000"
V4_PM = "0x498581fF718922c3f8e6A244956aF099B2652b2b"
V4_POSM = "0x7C5f5A4bBd8fD63184577525326123B519429bDc"
MORPHO = "0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb"
FROM = "0x00000000000000000000000000000000000000aa"   # dummy caller for eth_call simulations

def sel(sig): return keccak(text=sig)[:4]
def topic(sig): return "0x" + keccak(text=sig).hex()

class Rpc:
    def __init__(self, urls):
        self.urls = urls; self.rr = itertools.count(); self.s = requests.Session()
        self.calls = 0; self.errors = 0
    def call(self, method, params, tries=6, urls=None):
        urls = urls or self.urls
        off = next(self.rr); err = None
        for i in range(off, off + tries):
            u = urls[i % len(urls)]
            try:
                self.calls += 1
                j = self.s.post(u, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=25).json()
                if "error" in j: raise RuntimeError(f"{u}: {str(j['error'])[:160]}")
                return j["result"]
            except Exception as e:
                err = e; self.errors += 1; time.sleep(0.2 + random.random() * 0.5)
        raise RuntimeError(err)

    def multicall(self, calls, block="latest", chunk=80):
        out = []
        for k in range(0, len(calls), chunk):
            part = calls[k:k + chunk]
            data = sel("aggregate3((address,bool,bytes)[])") + encode(["(address,bool,bytes)[]"], [[(to_checksum_address(t), True, cd) for t, cd in part]])
            r = self.call("eth_call", [{"to": MC3, "data": "0x" + data.hex()}, block])
            out += decode(["(bool,bytes)[]"], bytes.fromhex(r[2:]))[0]
        return out

    GAS_PRICE = 6_000_000  # wei; set by the scanner to the live gas price. MUST be realistic:
                           # some Uniswap V4 hooks charge a bigger fee when tx.gasprice > 0,
                           # so a gasPrice-0 eth_call shows "phantom" gaps that aren't real.
    def quote_routes(self, routes, amounts, block="latest", chunk=40):
        """routes: list of list of hop tuples. Uses QuoteHelper injected by state override."""
        HOP = "(uint8,address,address,address,uint24,int24,address)"
        outs = []
        for k in range(0, len(routes), chunk):
            rs, am = routes[k:k + chunk], amounts[k:k + chunk]
            data = sel(f"quoteMany({HOP}[][],uint256[])") + encode([f"{HOP}[][]", "uint256[]"], [rs, am])
            r = self.call("eth_call", [{"from": FROM, "to": QH_ADDR, "data": "0x" + data.hex(), "gas": hex(1_000_000_000),
                                        "gasPrice": hex(self.GAS_PRICE)}, block,
                                       {QH_ADDR: {"code": "0x" + QH_CODE.removeprefix("0x")}, FROM: {"balance": hex(10**26)}}])
            outs += list(decode(["uint256[]"], bytes.fromhex(r[2:]))[0])
        return outs
