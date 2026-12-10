"""LIVE SENDER — the only code in this project that signs. Active only when env LIVE=1 AND ARB_BOT_PK is set.

Before EVERY signature, in this order (any "no" = nothing is signed):
  1. single-instance lock held (flock on the data disk + host lease)  -> only one live instance can ever sign
  2. kill switch: killswitch.is_paused(strategy)  (dashboard toggle + data/STOP file)
  3. global hard stop: wallet balance >= WALLET_FLOOR_ETH (0.045 ETH)
  4. that strategy's daily loss limit (realised gas incl. reverts - profit, per Europe/Athens day) not hit,
     and today's loss + this tx's worst case still under the limit. When hit: paused until 00:00 Athens.
  5. no other tx in flight (one nonce at a time), rate cap, revert-streak breaker
  6. priority fee capped: <= share of expected profit AND <= a hard gwei cap
  7. eth_simulateV1 of the EXACT signed-to-be tx (from the bot wallet, to the real contract, real gas price, latest block)
     must succeed and show profit > gas + L1 fee (+ a small margin)
  8. worst-case cost (gas_limit x maxFee + L1 fee) <= the strategy's per-tx loss cap
The private key is read once from env ARB_BOT_PK, removed from the environment, never printed or logged."""
import csv, fcntl, json, os, socket, threading, time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import requests
from eth_abi import encode, decode

H = os.path.dirname(os.path.abspath(__file__)); ENGINE = os.path.abspath(os.path.join(H, ".."))
import sys; sys.path.insert(0, ENGINE)
import killswitch

D = os.path.join(ENGINE, "data")
ATH = ZoneInfo("Europe/Athens")
LIVE = os.environ.get("LIVE") == "1"
ADDRESS = "0x43c15F28D0648772818f6E9F4A020cABCc245dDe"
RECEIVER = "0xd7027521013aA8bE4d8c822AB16d0Ae03605e07f"
from eth_utils import to_checksum_address as _cs
CONTRACTS = {"arbitrage": _cs("0x04bc8f6e0f2e7d7eddcb61dc67af5cf69bce0781"), "liquidations": _cs("0x6fd85822a156081d0077676d51634d831abd83fa")}
RPCS = ["https://mainnet.base.org", "https://base-rpc.publicnode.com"]          # free public endpoints only
GPO = "0x420000000000000000000000000000000000000F"
ETH_USD_FEED = "0x71041dddad3595F9CEd3DcCFBe3D1F4b0a16Bb70"                     # Chainlink ETH/USD on Base
WALLET_FLOOR_ETH = 0.045
# the priority fee is a share of expected profit, but never more than this multiple of the current base fee
# (on Base we saw 0.012 gwei tips = most of the cost of a reverted tx). The bid needed to win races is not known yet.
PRIO_MAX_BASE_MULT = float(os.environ.get("PRIO_MAX_BASE_MULT", "0.25"))
# trades showing a large simulated gain that revert on-chain = the pools are not what we think (mispriced state)
MISMATCH_MIN_SIM_USD = 0.50       # simulated profit above this ...
MISMATCH_STREAK = 3              # ... followed by this many on-chain reverts in a row -> pause the strategy 60 min
MIN_NET_USD = 0.002            # simulated profit must beat gas by at least this
MAX_TX_PER_HOUR = 40           # per strategy
REVERT_STREAK_PAUSE = 8        # this many on-chain reverts in a row -> pause that strategy 30 min
SWEEP_MIN_USD = 5.0            # sweep a token to the receiver once this much profit sits in a contract
LEDGER_COLS = ["ts_utc", "athens_day", "strategy", "kind", "status", "tx", "block", "label", "size_usd", "expected_usd", "sim_profit_usd",
               "profit_usd", "fee_usd", "net_usd", "gas_used", "gas_limit", "prio_gwei", "profit_token", "note"]
def _sel(sig):
    from eth_utils import keccak
    return keccak(text=sig)[:4]
SWEEP_SEL = _sel("sweep(address)")

def athens_day(t=None): return datetime.fromtimestamp(t or time.time(), ATH).strftime("%Y-%m-%d")
def next_athens_midnight():
    n = datetime.now(ATH); return (n + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)

class Rpc:
    def __init__(self): self.s = requests.Session()
    def call(self, m, p, urls=None, tries=2):
        err = None
        for _ in range(tries):
            for u in urls or RPCS:
                try:
                    r = self.s.post(u, json={"jsonrpc": "2.0", "id": 1, "method": m, "params": p}, timeout=6).json()
                    if "error" in r: err = r["error"]; 
                    else: return r["result"]
                    if m == "eth_sendRawTransaction": raise RuntimeError(str(err)[:200])   # don't retry a rejected send elsewhere blindly
                except RuntimeError: raise
                except Exception as e: err = str(e)[:120]
        raise RuntimeError(f"{m} failed: {str(err)[:200]}")

class Sender:
    def __init__(self, log=print):
        self.log = log; self.rpc = Rpc(); self.lock = threading.RLock(); self.ready = False; self.why_not = ""
        self.strats = {}; self.inflight = None; self.nonce = None; self.balance = None; self.eth_usd = 0.0
        self.base = 0; self.t_base = 0; self.l1_per_byte = 0; self.t_l1 = 0; self.floor_hit = False
        self._acct = None; self._lockf = None
        os.makedirs(D, exist_ok=True)
        fn = os.path.join(D, "live_trades.csv"); new = not os.path.exists(fn)
        self.f = open(fn, "a", newline=""); self.w = csv.DictWriter(self.f, fieldnames=LEDGER_COLS, extrasaction="ignore")
        if new: self.w.writeheader(); self.f.flush()
        if not LIVE: self.why_not = "LIVE is not 1"; return
        threading.Thread(target=self._not_ready_state, daemon=True).start()
        pk = os.environ.pop("ARB_BOT_PK", None)
        if not pk: self.why_not = "ARB_BOT_PK not set"; self.log("LIVE sender: ARB_BOT_PK missing -> staying in practice mode"); return
        from eth_account import Account
        try: acct = Account.from_key(pk.strip())
        except Exception: self.why_not = "ARB_BOT_PK invalid"; self.log("LIVE sender: key invalid -> practice mode"); return
        finally: del pk
        if acct.address != ADDRESS: self.why_not = "key does not match bot wallet"; self.log("LIVE sender: key is not the bot wallet -> practice mode"); return
        if not self._single_instance(): return
        self._acct = acct
        for k, a in CONTRACTS.items():   # contracts must be ours: owner == bot wallet, receiver == Kenzo's Tangem
            o = decode(["address"], bytes.fromhex(self.rpc.call("eth_call", [{"to": a, "data": "0x8da5cb5b"}, "latest"])[2:]))[0]
            r = decode(["address"], bytes.fromhex(self.rpc.call("eth_call", [{"to": a, "data": "0xf7260d3e"}, "latest"])[2:]))[0]
            if o.lower() != ADDRESS.lower() or r.lower() != RECEIVER.lower():
                self.why_not = f"{k} contract owner/receiver mismatch"; self.log("LIVE sender: " + self.why_not); self._acct = None; return
        self.nonce = int(self.rpc.call("eth_getTransactionCount", [ADDRESS, "pending"]), 16)
        self._refresh_balance(); self._refresh_eth()
        self.ready = True
        self.log(f"LIVE sender READY: wallet {ADDRESS}, balance {self.balance:.5f} ETH, floor {WALLET_FLOOR_ETH} ETH, receiver {RECEIVER}")
        threading.Thread(target=self._bg, daemon=True, name="live-bg").start()

    def _not_ready_state(self):
        time.sleep(240)
        if not self.ready:
            p = os.path.join(D, "live_state.json")
            while not self.ready:
                json.dump(dict(t=time.time(), ready=False, why_not=self.why_not), open(p + ".tmp", "w")); os.replace(p + ".tmp", p); time.sleep(10)

    # ---------------------------------------------------------------- single instance
    def _single_instance(self):
        try:
            self._lockf = open(os.path.join(D, "live.lock"), "a+")
            fcntl.flock(self._lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.why_not = "another live process holds the lock"; self.log("LIVE sender: another instance holds live.lock -> practice mode"); return False
        # host lease: the previous instance (e.g. during a redeploy) must have stopped heart-beating for 30 s before we may sign
        lease = os.path.join(D, "live_lease.json"); me = socket.gethostname(); t_end = time.time() + 180
        while True:
            try: l = json.load(open(lease))
            except Exception: break
            if l.get("host") == me or time.time() - l.get("t", 0) > 30: break
            if time.time() > t_end:
                self.why_not = f"lease still held by {l.get('host')}"; self.log("LIVE sender: another instance is still heart-beating -> practice mode"); return False
            self.log("LIVE sender: waiting for the previous instance's lease to expire"); time.sleep(10)
        self._write_lease(); return True
    def _write_lease(self):
        p = os.path.join(D, "live_lease.json"); json.dump({"host": socket.gethostname(), "pid": os.getpid(), "t": time.time()}, open(p + ".tmp", "w")); os.replace(p + ".tmp", p)

    # ---------------------------------------------------------------- registration / accounting
    def register(self, name, day_limit, tx_limit, prio_share, max_prio_gwei):
        with self.lock:
            s = dict(day_limit=float(day_limit), tx_limit=float(tx_limit), prio_share=float(prio_share), max_prio_wei=int(max_prio_gwei * 1e9),
                     day=athens_day(), pnl_today=0.0, sends=[], streak=0, pause_until=0.0, unswept={}, mismatch=0)
            self.strats[name] = s; self._reload(name)
        self.log(f"LIVE sender: strategy '{name}' registered (loss limit ${day_limit:.2f}/day, per-tx cap ${tx_limit:.2f}, priority <= {prio_share:.0%} of profit and <= {max_prio_gwei} gwei)")
    def _reload(self, name):
        """Rebuild today's P&L and unswept profit from the ledger, so a restart can't reset the loss limit."""
        s = self.strats[name]; today = athens_day()
        try:
            for r in csv.DictReader(open(os.path.join(D, "live_trades.csv"))):
                if r["strategy"] != name: continue
                if r["kind"] == "trade" and r["status"] in ("success", "reverted", "dropped") and r["athens_day"] == today:
                    s["pnl_today"] += float(r["net_usd"] or 0)
                if r["kind"] == "trade" and r["status"] == "success" and r["profit_token"]:
                    s["unswept"][r["profit_token"]] = s["unswept"].get(r["profit_token"], 0) + float(r["profit_usd"] or 0)
                if r["kind"] == "sweep" and r["status"] == "success": s["unswept"][r["profit_token"]] = 0.0
        except FileNotFoundError: pass
    def _roll(self, s):
        d = athens_day()
        if s["day"] != d: s["day"] = d; s["pnl_today"] = 0.0
    def loss_used(self, name):
        s = self.strats[name]; self._roll(s); return max(0.0, -s["pnl_today"])

    def gate(self, name):
        """Return '' if this strategy may sign now, else the reason."""
        if not self.ready: return "not live: " + self.why_not
        if killswitch.is_paused(name): return "paused by kill switch"
        if self.floor_hit: return f"wallet below {WALLET_FLOOR_ETH} ETH (global hard stop)"
        s = self.strats[name]; self._roll(s)
        if self.loss_used(name) >= s["day_limit"]: return f"daily loss limit ${s['day_limit']:.2f} hit, paused until {next_athens_midnight():%H:%M} Athens"
        if time.time() < s["pause_until"]: return "revert streak breaker (paused 30 min)"
        if self.inflight: return "another tx in flight"
        s["sends"] = [t for t in s["sends"] if time.time() - t < 3600]
        if len(s["sends"]) >= MAX_TX_PER_HOUR: return "hourly tx cap"
        return ""

    # ---------------------------------------------------------------- chain helpers
    def _refresh_balance(self):
        self.balance = int(self.rpc.call("eth_getBalance", [ADDRESS, "latest"]), 16) / 1e18
        hit = self.balance < WALLET_FLOOR_ETH
        if hit and not self.floor_hit: self.log(f"GLOBAL HARD STOP: wallet {self.balance:.5f} ETH < {WALLET_FLOOR_ETH} ETH. All strategies paused.")
        self.floor_hit = hit
    def _refresh_eth(self):
        self.eth_usd = int(self.rpc.call("eth_call", [{"to": ETH_USD_FEED, "data": "0x50d25bcd"}, "latest"]), 16) / 1e8
    def _fees(self):
        if time.time() - self.t_base > 1.0:
            self.base = int(self.rpc.call("eth_getBlockByNumber", ["latest", False])["baseFeePerGas"], 16); self.t_base = time.time()
        if time.time() - self.t_l1 > 15:
            r = self.rpc.call("eth_call", [{"to": GPO, "data": "0x" + (_sel("getL1FeeUpperBound(uint256)") + encode(["uint256"], [1000])).hex()}, "latest"])
            self.l1_per_byte = int(r, 16) / 1000; self.t_l1 = time.time()
        return self.base, self.l1_per_byte
    def _bg(self):
        n = 0
        while True:
            time.sleep(5); n += 1
            try:
                self._write_lease()
                if n % 3 == 0: self._refresh_balance()
                if n % 12 == 0: self._refresh_eth()
                if n % 360 == 1: self._maybe_sweep()
                self._state()
            except Exception as e: self.log(f"live bg: {str(e)[:120]}")
    def _state(self):
        st = dict(t=time.time(), ready=self.ready, why_not=self.why_not, balance_eth=self.balance, floor_eth=WALLET_FLOOR_ETH, floor_hit=self.floor_hit,
                  inflight=bool(self.inflight), receiver=RECEIVER, contracts=CONTRACTS, strategies={})
        for k, s in self.strats.items():
            st["strategies"][k] = dict(loss_used=round(self.loss_used(k), 4), day_limit=s["day_limit"], pnl_today=round(s["pnl_today"], 4),
                                       gate=self.gate(k) if not self.inflight else "", streak=s["streak"])
        p = os.path.join(D, "live_state.json"); json.dump(st, open(p + ".tmp", "w")); os.replace(p + ".tmp", p)

    # ---------------------------------------------------------------- the send path
    def try_send(self, name, data, gas_hint, expected_usd, profit_fn, label="", size_usd=0.0, prio_wei=None, profit_token="", kind="trade", gas_cap=None):
        """Returns the tx hash if sent, else None. profit_fn(logs) -> (profit_usd, profit_token)."""
        if not self.ready: return None
        with self.lock:
            why = self.gate(name) if kind == "trade" else ("" if self.ready and not self.inflight and not self.floor_hit else "busy/stop")
            if why: return self._skip(name, label, why)
            s = self.strats[name]; to = CONTRACTS[name]
            try:
                base, l1pb = self._fees(); eth = self.eth_usd or 1500.0
                g = max(int(gas_hint or 0), 100_000)
                cap_by_profit = int(s["prio_share"] * max(expected_usd, 0) / eth * 1e18 / g)
                prio = min(int(prio_wei) if prio_wei is not None else cap_by_profit, cap_by_profit, s["max_prio_wei"]) if kind == "trade" else 1_000_000
                prio = max(prio, 0)
                if kind == "trade": prio = min(prio, int(base * PRIO_MAX_BASE_MULT))      # never tip much more than the base fee
                max_fee = base * 2 + prio + 1
                glim = min(int(gas_cap or 3_000_000), int(g * 1.3) + 40_000)
                call = {"from": ADDRESS, "to": to, "data": "0x" + data.hex(), "gas": hex(glim), "maxFeePerGas": hex(max_fee), "maxPriorityFeePerGas": hex(prio),
                        "nonce": hex(self.nonce)}
                t0 = time.time()
                r = self.rpc.call("eth_simulateV1", [{"blockStateCalls": [{"calls": [call]}], "validation": True}, "latest"], tries=1)
                c = r[0]["calls"][0]; ok = c.get("status") == "0x1"; gas_used = int(c.get("gasUsed", "0x0"), 16)
                sim_ms = (time.time() - t0) * 1000
                l1 = (len(data) + 120) * l1pb
                if not ok: return self._skip(name, label, "pre-send simulation reverted (gap gone)", sim_ms)
                prof_usd, ptok = profit_fn(c.get("logs", [])) if kind == "trade" else (0.0, profit_token)
                cost = (gas_used * (base + prio) + l1) / 1e18 * eth
                net = prof_usd - cost
                if kind == "trade" and net < MIN_NET_USD: return self._skip(name, label, f"simulated profit ${prof_usd:.4f} minus gas ${cost:.4f} = ${net:.4f}, below the ${MIN_NET_USD} minimum", sim_ms)
                glim = min(glim, int(gas_used * 1.25) + 30_000)
                worst = (glim * max_fee + l1) / 1e18 * eth
                if kind == "trade" and worst > s["tx_limit"] and prio > 0:      # shrink the priority fee so a revert can never cost more than the per-tx cap
                    fit = int((s["tx_limit"] * 0.95 / eth * 1e18 - l1) / glim) - base * 2 - 1
                    prio = max(0, min(prio, fit)); max_fee = base * 2 + prio + 1
                    worst = (glim * max_fee + l1) / 1e18 * eth; cost = (gas_used * (base + prio) + l1) / 1e18 * eth
                if kind == "trade":
                    if worst > s["tx_limit"]: return self._skip(name, label, f"worst-case cost ${worst:.4f} > per-tx cap ${s['tx_limit']:.2f}", sim_ms)
                    if self.loss_used(name) + worst > s["day_limit"]: return self._skip(name, label, "would exceed daily loss limit", sim_ms)
                tx = dict(type=2, chainId=8453, nonce=self.nonce, to=to, value=0, data=data, gas=glim, maxFeePerGas=max_fee, maxPriorityFeePerGas=prio)
                if killswitch.is_paused(name) and kind == "trade": return self._skip(name, label, "paused by kill switch")
                raw = "0x" + bytes(self._acct.sign_transaction(tx).raw_transaction).hex()
                try: h = self.rpc.call("eth_sendRawTransaction", [raw], urls=RPCS[:1], tries=1)
                except Exception as e:
                    msg = str(e)
                    if "nonce" in msg.lower(): self.nonce = int(self.rpc.call("eth_getTransactionCount", [ADDRESS, "pending"]), 16)
                    return self._skip(name, label, "send rejected: " + msg[:100])
                try: self.rpc.call("eth_sendRawTransaction", [raw], urls=RPCS[1:], tries=1)   # second broadcast, harmless if duplicate
                except Exception: pass
                self.nonce += 1; s["sends"].append(time.time())
                self.inflight = dict(h=h, t=time.time(), name=name, kind=kind, label=label, size=size_usd, exp=expected_usd, sim=prof_usd, glim=glim, prio=prio,
                                     profit_fn=profit_fn, ptok=ptok)
                self._row(name, kind, "sent", h, "", label, size_usd, expected_usd, prof_usd, "", "", "", "", glim, prio, ptok, f"sim {sim_ms:.0f} ms, est net ${net:.4f}")
                self.log(f"LIVE {name} SENT {h} {label} size ${size_usd:.0f} sim profit ${prof_usd:.4f} est gas ${cost:.4f} prio {prio/1e9:.4f} gwei")
                threading.Thread(target=self._watch, args=(dict(self.inflight),), daemon=True).start()
                return h
            except Exception as e:
                return self._skip(name, label, "sender error: " + str(e)[:120])

    def _skip(self, name, label, why, sim_ms=0):
        st = self.strats.get(name)
        if st is not None:
            st.setdefault("skips", 0); st["skips"] += 1
            if st["skips"] % 50 == 1 or not why.startswith(("pre-send", "simulated profit", "another tx")):
                self.log(f"LIVE {name} skip: {why} ({label})")
        try:
            with open(os.path.join(D, "live_skips.csv"), "a") as f: f.write(f"{time.time():.0f},{name},{label.replace(',', ' ')},{why.replace(',', ' ')}\n")
        except Exception: pass
        return None

    def _watch(self, it):
        rc = None; t0 = time.time()
        while time.time() - t0 < 90:
            try:
                rc = self.rpc.call("eth_getTransactionReceipt", [it["h"]], tries=1)
                if rc: break
            except Exception: pass
            time.sleep(0.3)
        with self.lock:
            name = it["name"]; s = self.strats[name]; eth = self.eth_usd or 1500.0
            if not rc:
                self.nonce = int(self.rpc.call("eth_getTransactionCount", [ADDRESS, "pending"]), 16)
                self._row(name, it["kind"], "dropped", it["h"], "", it["label"], it["size"], it["exp"], it["sim"], 0, 0, 0, 0, it["glim"], it["prio"], it["ptok"], "no receipt in 90 s")
                self.log(f"LIVE {name} tx {it['h']} not mined in 90 s (dropped?)"); self.inflight = None; return
            fee = (int(rc["gasUsed"], 16) * int(rc["effectiveGasPrice"], 16) + int(rc.get("l1Fee", "0x0"), 16)) / 1e18 * eth
            ok = rc["status"] == "0x1"
            prof, ptok = (it["profit_fn"](rc.get("logs", [])) if ok and it["kind"] == "trade" else (0.0, it["ptok"]))
            net = prof - fee
            if it["kind"] == "trade":
                s["pnl_today"] += net
                s["streak"] = 0 if ok else s["streak"] + 1
                if ok: s["mismatch"] = 0
                elif float(it["sim"] or 0) >= MISMATCH_MIN_SIM_USD:
                    s["mismatch"] = s.get("mismatch", 0) + 1
                    if s["mismatch"] >= MISMATCH_STREAK:
                        s["pause_until"] = max(s["pause_until"], time.time() + 3600); s["mismatch"] = 0
                        self.log(f"LIVE {name}: {MISMATCH_STREAK} reverts in a row on trades the simulation said were worth > ${MISMATCH_MIN_SIM_USD:.2f} -> paused 60 min (pool state looks wrong)")
                if s["streak"] >= REVERT_STREAK_PAUSE: s["pause_until"] = time.time() + 1800; s["streak"] = 0; self.log(f"LIVE {name}: {REVERT_STREAK_PAUSE} reverts in a row -> paused 30 min")
                if ok and ptok: s["unswept"][ptok] = s["unswept"].get(ptok, 0) + prof
            elif ok: s["unswept"][it["ptok"]] = 0.0
            self._row(name, it["kind"], "success" if ok else "reverted", it["h"], int(rc["blockNumber"], 16), it["label"], it["size"], it["exp"], it["sim"],
                      prof, fee, net, int(rc["gasUsed"], 16), it["glim"], it["prio"], ptok, "")
            self.log(f"LIVE {name} {'SUCCESS' if ok else 'REVERTED'} {it['h']} profit ${prof:.4f} fee ${fee:.4f} net ${net:.4f} | today ${s['pnl_today']:.4f}, loss used ${self.loss_used(name):.4f}/{s['day_limit']:.2f}")
            if self.loss_used(name) >= s["day_limit"]: self.log(f"LIVE {name}: DAILY LOSS LIMIT HIT -> paused until 00:00 Athens")
            self.inflight = None
        try: self._refresh_balance()
        except Exception: pass

    def _row(self, name, kind, status, h, blk, label, size, exp, sim, prof, fee, net, gas_used, glim, prio, ptok, note):
        f2 = lambda v: f"{v:.5f}" if isinstance(v, float) else v
        self.w.writerow(dict(ts_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z", athens_day=athens_day(), strategy=name, kind=kind, status=status,
                             tx=h, block=blk, label=label, size_usd=f2(float(size or 0)), expected_usd=f2(float(exp or 0)), sim_profit_usd=f2(float(sim or 0)),
                             profit_usd=f2(prof) if prof != "" else "", fee_usd=f2(fee) if fee != "" else "", net_usd=f2(net) if net != "" else "",
                             gas_used=gas_used, gas_limit=glim, prio_gwei=f"{prio / 1e9:.5f}", profit_token=ptok, note=note))
        self.f.flush()

    # ---------------------------------------------------------------- profit sweep (only ever to RECEIVER, enforced on-chain)
    def _maybe_sweep(self):
        for name, s in list(self.strats.items()):
            for tok, usd in list(s["unswept"].items()):
                if usd < SWEEP_MIN_USD or not tok: continue
                data = SWEEP_SEL + encode(["address"], [tok])
                self.log(f"LIVE {name}: sweeping ~${usd:.2f} of {tok} to {RECEIVER}")
                self.try_send(name, data, 80_000, 0.0, None, label=f"sweep {tok[:10]}", kind="sweep", profit_token=tok, gas_cap=200_000)
                return

SENDER = None; _SL = threading.Lock()
def get(log=print):
    global SENDER
    with _SL:
        if SENDER is None: SENDER = Sender(log)
        return SENDER
