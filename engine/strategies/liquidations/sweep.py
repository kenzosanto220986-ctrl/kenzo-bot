"""Profit sweep — DESIGNED, NOT ACTIVE.

Profits accumulate inside the FlashLiquidator contract (each liquidation ends with the profit token in the contract).
The sweep moves them to Kenzo's main wallet with the contract's owner-only `withdraw(token, to)`.

Safety design:
  * Off by default: config.SWEEP["enabled"] is False and "to" is None. While either holds, plan() returns nothing.
  * The destination must be entered twice independently ("to" and "to_confirm_last4"); a mismatch disables the sweep.
  * Only allow-listed tokens (USDC/WETH/EURC by default), only above threshold_usd, at most once per token per
    min_hours_between, and only if the sweep tx costs less than max_gas_usd.
  * The bot wallet only ever sends to the fixed destination; there is no code path that takes a destination from
    anywhere else (no API, no chat input). Changing it requires editing config and restarting.
  * In DRY_RUN, plan() only logs what it would sweep. The sending side (when it exists) lives in the single live
    sender, behind the same kill switch and daily loss limit as the strategy.
  * Later hardening option: redeploy with an immutable `profitReceiver` so withdraw() can only ever pay Kenzo's
    address even if the bot key leaks.
"""
import time
from eth_abi import encode, decode
from eth_utils import to_checksum_address, is_address
import liq_config as C
from rpc import sel

class Sweep:
    def __init__(self, rpc, prices, routes, contract, log):
        self.rpc, self.prices, self.routes, self.contract, self.log = rpc, prices, routes, contract, log
        self.last = {}

    def check_config(self):
        s = C.SWEEP
        if not s["enabled"]: return False, "disabled"
        if not s["to"] or not is_address(s["to"]): return False, "no destination address set"
        if (s.get("to_confirm_last4") or "").lower() != s["to"][-4:].lower(): return False, "destination confirmation mismatch"
        if to_checksum_address(s["to"]) != s["to"]: return False, "destination must be checksummed"
        return True, ""

    def plan(self):
        """Return a list of (token, amount, usd, calldata) the sweep would send now. Empty when disabled."""
        ok, why = self.check_config()
        if not ok: return []
        sym2addr = {self.routes.sym(t): t for t in self.routes.tok}
        out = []
        for symbol in C.SWEEP["tokens"]:
            t = sym2addr.get(symbol)
            if not t or time.time() - self.last.get(t, 0) < C.SWEEP["min_hours_between"] * 3600: continue
            r = self.rpc.multicall([(t, sel("balanceOf(address)") + encode(["address"], [to_checksum_address(self.contract)]))])
            bal = decode(["uint256"], r[0][1])[0] if r[0][0] else 0
            usd = bal / 10 ** self.routes.dec(t) * self.prices.get(t, 0)
            if usd < C.SWEEP["threshold_usd"]: continue
            data = sel("withdraw(address,address)") + encode(["address", "address"], [to_checksum_address(t), C.SWEEP["to"]])
            out.append((t, bal, usd, data))
            if C.DRY_RUN: self.log(f"SWEEP (dry-run) would withdraw {usd:,.2f} USD of {symbol} to {C.SWEEP['to']}")
        return out
