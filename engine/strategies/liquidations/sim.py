"""Simulate the exact liquidation tx before (hypothetically) sending it: eth_simulateV1 on the live chain with
FlashLiquidator injected by state override at a dummy address (owner 0x..5151). Nothing is signed or sent."""
import os, time
from eth_abi import encode, decode
from eth_utils import to_checksum_address as cs
import liq_config as C
from rpc import sel, topic
H = os.path.dirname(os.path.abspath(__file__))
CODE = open(os.path.join(H, "flashliquidator_runtime_owner5151.hex")).read().strip()
T_LIQ = topic("Liquidated(uint8,address,address,uint256)")
GPO = "0x420000000000000000000000000000000000000F"
ERRS = {sel("NotProfitable(uint256,uint256)"): "NotProfitable", sel("ProtocolError(uint256)"): "ProtocolError", sel("BadRoute()"): "BadRoute",
        sel("NotOwner()"): "NotOwner", sel("BadCallback()"): "BadCallback",
        # Aave V3.2+ custom errors we expect to see
        sel("HealthFactorNotBelowThreshold()"): "Aave:HealthFactorNotBelowThreshold", sel("MustNotLeaveDust()"): "Aave:MustNotLeaveDust",
        sel("CollateralCannotBeLiquidated()"): "Aave:CollateralCannotBeLiquidated", sel("SpecifiedCurrencyNotBorrowedByUser()"): "Aave:DebtNotBorrowed",
        sel("InvalidAmount()"): "Aave:InvalidAmount"}
AAVE_CODES = {"45": "Aave:HealthFactorNotBelowThreshold", "103": "Aave:MustNotLeaveDust", "46": "Aave:CollateralCannotBeLiquidated"}

class Simulator:
    def __init__(self, rpc, sim_rpc, prices, routes):
        self.rpc, self.sim, self.prices, self.routes = rpc, sim_rpc, prices, routes
        self.basefee = 0; self.l1_per_byte_usd = 0.0; self.t_fee = 0; self.flash_bal = {}

    def refresh_fees(self):
        b = self.rpc.call("eth_getBlockByNumber", ["latest", False])
        self.basefee = int(b["baseFeePerGas"], 16)            # (eth_call runs with basefee 0, so read it from the block)
        r = self.rpc.multicall([(GPO, sel("getL1FeeUpperBound(uint256)") + encode(["uint256"], [1000]))])
        l1 = decode(["uint256"], r[0][1])[0] if r[0][0] else 0
        self.l1_per_byte_usd = l1 / 1e18 * self.prices[C.WETH.lower()] / 1000
        self.t_fee = time.time()

    def lender_for(self, token, amount):
        """0 = Morpho (0% fee) if it holds enough of the token, else 1 = Balancer (0% fee)."""
        r = self.rpc.multicall([(token, sel("balanceOf(address)") + encode(["address"], [cs(C.MORPHO)])),
                                (token, sel("balanceOf(address)") + encode(["address"], [cs(C.BALANCER)]))])
        mb = decode(["uint256"], r[0][1])[0] if r[0][0] else 0; bb = decode(["uint256"], r[1][1])[0] if r[1][0] else 0
        if mb >= amount: return 0
        if bb >= amount: return 1
        return None

    def run(self, plan, min_profit=0, prio_wei=0, block="latest"):
        if time.time() - self.t_fee > 5: self.refresh_fees()
        args = {}
        if "flash" in plan:
            lender = self.lender_for(*plan["flash"])
            if lender is None: return dict(ok=False, err="no-flash-liquidity", profit=0, gas=0, rtt=0, data=b"")
            args["lender"] = lender
        data = plan["calldata"](min_profit, **args)
        call = {"from": C.DRY_RUN_OWNER, "to": C.DRY_RUN_CONTRACT, "data": "0x" + data.hex(), "gas": hex(C.GAS_CAP),
                "maxFeePerGas": hex(self.basefee * 2 + prio_wei + 1), "maxPriorityFeePerGas": hex(prio_wei)}
        t0 = time.time()
        r = self.sim.call("eth_simulateV1", [{"blockStateCalls": [{"calls": [call], "stateOverrides": {
            C.DRY_RUN_CONTRACT: {"code": CODE}, C.DRY_RUN_OWNER: {"balance": hex(10 ** 21)}}}], "validation": True}, block], tries=3)
        rtt = (time.time() - t0) * 1000
        c = r[0]["calls"][0]; ok = c.get("status") == "0x1"
        gas = int(c.get("gasUsed", "0x0"), 16); profit = 0
        for lg in c.get("logs", []):
            if lg["topics"][0] == T_LIQ: profit = decode(["uint256"], bytes.fromhex(lg["data"][2:]))[0]
        tok = plan["profit_token"]
        profit_usd = profit / 10 ** self.routes.dec(tok) * self.prices.get(tok, 0)
        return dict(ok=ok, err="" if ok else self.why(c), profit=profit, profit_usd=profit_usd, gas=gas, rtt=rtt, data=data,
                    block=int(r[0].get("number", "0x0"), 16))

    def why(self, c):
        rd = c.get("returnData") or "0x"
        if rd in ("0x", ""): rd = (c.get("error") or {}).get("data") or "0x"
        b = bytes.fromhex(rd[2:]) if isinstance(rd, str) and len(rd) > 2 else b""
        if b[:4] in ERRS:
            n = ERRS[b[:4]]
            if n == "ProtocolError": return f"ProtocolError({decode(['uint256'], b[4:36])[0]})"
            return n
        if b[:4] == bytes.fromhex("08c379a0"):
            try:
                m = decode(["string"], b[4:])[0][:60]; return AAVE_CODES.get(m, "revert:" + m)
            except Exception: pass
        return (((c.get("error") or {}).get("message") or "revert") + (" 0x" + b[:4].hex() if b else ""))[:80]

    def economics(self, res):
        """Gas cost and the priority fee we'd bid (a share of the expected net bonus, capped)."""
        eth = self.prices[C.WETH.lower()]
        base_usd = res["gas"] * self.basefee / 1e18 * eth + len(res["data"]) * self.l1_per_byte_usd
        pre = res["profit_usd"] - base_usd
        prio_wei = 0
        if pre > 0 and res["gas"]:
            prio_wei = int(C.PRIORITY_SHARE_OF_BONUS * pre / eth * 1e18 / res["gas"])
            prio_wei = min(prio_wei, int(C.MAX_PRIORITY_GWEI * 1e9))
        prio_usd = res["gas"] * prio_wei / 1e18 * eth
        return dict(base_usd=base_usd, prio_wei=prio_wei, prio_usd=prio_usd, net_usd=res["profit_usd"] - base_usd - prio_usd,
                    revert_cost_usd=(min(res["gas"], 150_000) * (self.basefee + prio_wei)) / 1e18 * eth + len(res["data"]) * self.l1_per_byte_usd)
