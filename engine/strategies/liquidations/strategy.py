"""Liquidation strategy (DRY RUN). Tracks borrowers, reacts to oracle updates + a block-driven refresh,
simulates the exact liquidation tx, and logs what we would have done next to who actually liquidated.
No keys are read, nothing is signed or sent."""
import asyncio, json, os, sys, time, threading, queue, traceback, collections
H = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, H)
import websockets
from eth_abi import decode
import liq_config as C
from rpc import Rpc, topic, sel
from routes import Routes
from tracker import Prices, Morpho, Aave, Moonwell, META
from sim import Simulator, T_LIQ
from sweep import Sweep
from ledger import Csv, LossGuard, ts, OPP_COLS, ACT_COLS, SKIP_COLS, D
import backfill as BF

T_ANSWER = topic("AnswerUpdated(int256,uint256,uint256)")
T_M_LIQ = topic("Liquidate(bytes32,address,address,uint256,uint256,uint256,uint256,uint256)")
T_A_LIQ = topic("LiquidationCall(address,address,address,uint256,uint256,address,bool)")
T_W_LIQ = topic("LiquidateBorrow(address,address,uint256,address,uint256)")
MW = [a.lower() for a in META["mw"]]

class Strategy:
    def __init__(self, log=None):
        self.logf = open(os.path.join(D, "liq.log"), "a")
        self._log = log
        self.rpc = Rpc(C.HTTP_URLS, C.RPC_MIN_INTERVAL); self.simrpc = Rpc(C.SIM_URLS, 0.1)
        self.prices = Prices(); self.routes = Routes(self.rpc, self.prices, self.log)
        self.morpho = Morpho(self.rpc, self.prices, self.routes, self.log)
        self.aave = Aave(self.rpc, self.prices, self.routes, self.log)
        self.mw = Moonwell(self.rpc, self.prices, self.routes, self.log)
        self.sim = Simulator(self.rpc, self.simrpc, self.prices, self.routes); self.guard = LossGuard()
        self.sweep = Sweep(self.rpc, self.prices, self.routes, C.DRY_RUN_CONTRACT, self.log); self.t_sweep = 0
        self.opp = Csv("opportunities.csv", OPP_COLS); self.act = Csv("actual_liquidations.csv", ACT_COLS); self.skip = Csv("skipped.csv", SKIP_COLS)
        self.q = queue.Queue(); self.oracle_evt = threading.Event(); self._oracle_tick = False; self.seen_logs = set()
        self.flags = {}; self.last_sim = {}; self.skipped_logged = {}; self.head = 0
        self.dirty = {"morpho": set(), "aave": set(), "moonwell": set()}
        self.stats = collections.Counter(); self.t0 = time.time(); self.stop = False
        self.live = None; self.live_addr = ""
        if not C.DRY_RUN:
            from live import sender as _sender
            sd = _sender.get(self.log)
            if sd.ready:
                sd.register("liquidations", C.MAX_LOSS_PER_DAY_USD, C.MAX_LOSS_PER_TX_USD, C.PRIORITY_SHARE_OF_BONUS, C.MAX_PRIORITY_GWEI)
                self.live, self.live_addr = sd, _sender.CONTRACTS["liquidations"].lower()
                self.log("strategy 'liquidations' is LIVE")
            else: self.log(f"LIVE=1 but sender not ready ({sd.why_not}); liquidations stays in practice mode")

    def log(self, m):
        line = f"[{time.strftime('%H:%M:%S')}] {m}"
        print(line, flush=True); self.logf.write(line + "\n"); self.logf.flush()

    # ------------------------------------------------------------ bootstrap
    def bootstrap(self):
        st = BF.load(); head = self.rpc.block()
        if st["cursor"] < head - 10:
            self.log(f"borrower set: catching up events {st['cursor']:,} -> {head:,}")
            BF.update(Rpc(C.HTTP_URLS, 0.25), st, head)
        self.log(f"borrower set from events: {BF.summary(st)}")
        self.aave.load(); self.mw.load()
        self.morpho.load_markets(list(st["morpho"].keys())); self.morpho.add_accounts(st["morpho"])
        colls = {m["coll"] for m in self.morpho.markets.values()} | set(self.aave.reserves) | {v["underlying"] for v in self.mw.mk.values()}
        debts = {m["loan"] for m in self.morpho.markets.values()} | set(self.aave.reserves) | {v["underlying"] for v in self.mw.mk.values()}
        from routes import HUBS
        self.routes.discover(colls, debts | set(HUBS))
        self.routes.refresh_depth()
        t = time.time(); self.morpho.refresh_positions(); self.morpho.refresh_markets()
        self.log(f"morpho: {len(self.morpho.pos)} open borrow positions in kept markets ({time.time()-t:.0f}s)")
        self.aave.accounts = set(st["aave"]); t = time.time(); self.aave.refresh(self.aave.accounts)
        self.log(f"aave: {len(self.aave.data)} of {len(self.aave.accounts)} accounts have debt ({time.time()-t:.0f}s)")
        self.mw.accounts = set(st["moonwell"]); t = time.time(); self.mw.refresh(self.mw.accounts)
        low = [a for a, (liq, sh) in self.mw.liq.items() if sh > 0 or liq < 25_000]
        self.mw.refresh_snapshots(low)
        self.log(f"moonwell: {len(self.mw.snap)} borrowers with debt among {len(low)} low-liquidity accounts ({time.time()-t:.0f}s)")
        self.rescan_iters = {}; self.t_full = time.time(); self.t_prices = time.time(); self.t_status = 0

    # ------------------------------------------------------------ websocket (push: protocol events + oracle updates)
    async def ws_reader(self, url):
        subs = [{"address": [C.MORPHO, C.AAVE_POOL] + MW}, {"topics": [[T_ANSWER]]}]
        while not self.stop:
            try:
                async with websockets.connect(url, max_size=2 ** 24, ping_interval=20) as ws:
                    for i, f in enumerate(subs):
                        await ws.send(json.dumps({"jsonrpc": "2.0", "id": i + 1, "method": "eth_subscribe", "params": ["logs", f]}))
                    self.log(f"ws connected {url}")
                    async for msg in ws:
                        j = json.loads(msg); r = j.get("params", {}).get("result")
                        if isinstance(r, dict) and "topics" in r:
                            k = (r.get("transactionHash"), r.get("logIndex"))
                            if k in self.seen_logs: continue
                            self.seen_logs.add(k); self.q.put((time.time(), r))
            except Exception as e:
                self.log(f"ws {url} dropped: {str(e)[:80]}"); await asyncio.sleep(3)

    def start_ws(self):
        def run():
            async def main(): await asyncio.gather(*[self.ws_reader(u) for u in C.WS_URLS])
            asyncio.run(main())
        threading.Thread(target=run, daemon=True).start()

    def drain(self):
        while True:
            try: trecv, l = self.q.get_nowait()
            except queue.Empty: return
            if len(self.seen_logs) > 200_000: self.seen_logs.clear()
            t0 = l["topics"][0]; a = l["address"].lower(); blk = int(l["blockNumber"], 16); self.head = max(self.head, blk)
            if t0 == T_ANSWER:
                self.stats["oracle_updates"] += 1; self.oracle_evt.set(); continue
            if t0 not in BF.M: continue
            proto, acct = BF.account(l); acct = acct.lower()
            if proto == "morpho":
                mid = l["topics"][1].lower()
                if mid in self.morpho.markets:
                    self.morpho.markets[mid]["accounts"].add(acct); self.dirty["morpho"].add((mid, acct))
            elif proto == "aave": self.aave.accounts.add(acct); self.dirty["aave"].add(acct)
            else: self.mw.accounts.add(acct); self.dirty["moonwell"].add(acct)
            if t0 in (T_M_LIQ, T_A_LIQ, T_W_LIQ):
                try: self.record_actual(trecv, l, proto, acct, blk)
                except Exception as e: self.log(f"record_actual error {e}")

    # ------------------------------------------------------------ actual liquidations vs our view
    def record_actual(self, trecv, l, proto, acct, blk):
        d = bytes.fromhex(l["data"][2:]); P = self.prices; dec = self.routes.dec
        market, liquidator, repaid_usd, bonus = "", "", 0.0, 0.0
        if proto == "morpho":
            mid = l["topics"][1].lower(); market = mid[:10]; liquidator = "0x" + l["topics"][2][-40:]
            rep, _, seized = decode(["uint256"] * 3, d[:96]); m = self.morpho.markets.get(mid)
            key = f"morpho:{mid[:10]}:{acct}"; tracked = m is not None and acct in m["accounts"]
            if m and m.get("price"):
                ld = dec(m["loan"]); px = P.get(m["loan"], 0)
                repaid_usd = rep / 10 ** ld * px; bonus = (seized * m["price"] / 10 ** 36 - rep) / 10 ** ld * px
            elif not m: market += "(unlisted/skipped)"
        elif proto == "aave":
            ca, da = "0x" + l["topics"][1][-40:], "0x" + l["topics"][2][-40:]
            cover, got = decode(["uint256", "uint256"], d[:64]); liquidator = "0x" + d[64 + 12:96].hex()
            market = f"{self.sym(ca)}/{self.sym(da)}"
            repaid_usd = cover / 10 ** dec(da) * P.get(da, 0); bonus = got / 10 ** dec(ca) * P.get(ca, 0) - repaid_usd
            key = f"aave:{acct}"; tracked = acct in self.aave.data
        else:
            liquidator = "0x" + d[12:32].hex(); rep = decode(["uint256"], d[64:96])[0]; mc = "0x" + d[96 + 12:128].hex(); seize = decode(["uint256"], d[128:160])[0]
            md = l["address"].lower(); und_d = META["mw"].get(md, {}).get("underlying", ""); mcm = self.mw.mk.get(mc, {})
            market = f"{META['mw'].get(md, {}).get('symbol', md[:8])}->{mcm.get('symbol', mc[:8])}"
            repaid_usd = rep / 10 ** dec(und_d) * P.get(und_d, 0)
            if mcm.get("price"): bonus = seize * mcm.get("er", 0) / 1e18 * mcm["price"] / 1e36 - repaid_usd
            key = f"moonwell:{acct}"; tracked = acct in self.mw.snap
        f = self.flags.get(key)
        if f is None: verdict = "missed: not tracked (unlisted market / outside event window / no debt seen)" if not tracked else "missed: tracked but never seen liquidatable before it was taken"
        elif f["best_net"] > 0: verdict = f"would have sent (net ${f['best_net']:.2f}); race outcome unknown"
        elif f["last_err"]: verdict = f"flagged; our sim failed: {f['last_err']}"
        else: verdict = "flagged; not profitable for us"
        self.stats["actual_" + proto] += 1; self.stats["actual_bonus_usd"] += max(bonus, 0)
        if f and f["best_net"] > 0: self.stats["actual_we_would_have_sent"] += 1
        if f: self.stats["actual_we_flagged"] += 1
        self.act.row(time=ts(), block=blk, tx=l["transactionHash"], proto=proto, borrower=acct, market=market, liquidator=liquidator,
                     repaid_usd=round(repaid_usd, 2), bonus_usd_est=round(bonus, 2), tracked=tracked, we_flagged=bool(f),
                     first_flag_time=f and f["first_time_s"], lead_s=f and round(trecv - f["first_time"], 2), our_best_net_usd=f and round(f["best_net"], 2),
                     our_last_err=f and f["last_err"], verdict=verdict)
        self.log(f"ACTUAL {proto} {market} borrower {acct[:10]} by {liquidator[:10]} repaid ${repaid_usd:,.0f} bonus ~${bonus:,.2f} -> {verdict}")

    def sym(self, t): return self.routes.sym(t)

    # ------------------------------------------------------------ periodic refresh
    def rescan_step(self, proto, items, refresh, budget):
        it = self.rescan_iters.get(proto)
        if it is None or not it[1]:
            self.rescan_iters[proto] = it = [0, list(items)]
        chunk = it[1][:budget]; it[1] = it[1][budget:]
        if chunk: refresh(chunk)

    def tick(self):
        self.head = max(self.head, self.rpc.block())
        if time.time() - self.t_prices > 30:
            self.aave.refresh_prices(); self.mw.refresh_prices(); self.t_prices = time.time()
        if self.dirty["morpho"]: self.morpho.refresh_positions(list(self.dirty["morpho"])); self.dirty["morpho"].clear()
        self.morpho.refresh_markets()
        n = self.stats["ticks"]
        def due(c):   # HF < 1.03 (or any oracle update) every tick, the rest of the watchlist every 5th tick; stuck bad debt (HF < 0.5) never
            return c["debt_usd"] >= C.MIN_DEBT_USD and 0.5 <= c["hf"] < C.WATCH_HF and (c["hf"] < 1.03 or n % 5 == 0 or self._oracle_tick)
        aw = {c["acct"] for c in self.aave.scan() if due(c)} | self.dirty["aave"]
        if aw: self.aave.refresh(aw)
        self.dirty["aave"].clear()
        mw_watch = {c["acct"] for c in self.mw.scan() if due(c)} | self.dirty["moonwell"]
        if mw_watch:
            self.mw.refresh(mw_watch)
            if self.dirty["moonwell"]: self.mw.refresh_snapshots(list(self.dirty["moonwell"]))
        self.dirty["moonwell"].clear()
        # slow background full rescan (every other tick)
        if n % 2: self.stats["ticks"] += 1; return
        self.rescan_step("aave", self.aave.accounts, self.aave.refresh, 100)
        self.rescan_step("morpho", [(mid, a) for mid, m in self.morpho.markets.items() for a in m["accounts"]], self.morpho.refresh_positions, 200)
        self.rescan_step("moonwell", self.mw.accounts, lambda ch: (self.mw.refresh(ch), self.mw.refresh_snapshots([a for a in ch if a in self.mw.liq and (self.mw.liq[a][1] > 0 or self.mw.liq[a][0] < 25_000)])), 20)
        self.stats["ticks"] += 1

    def evaluate(self):
        cands = self.morpho.scan() + self.aave.scan() + self.mw.scan()
        self.stats["dust_positions_ignored"] = sum(1 for c in cands if c["debt_usd"] < C.MIN_DEBT_USD)
        self.stats["bad_debt_positions_ignored"] = sum(1 for c in cands if c["hf"] < 0.5 and c["debt_usd"] >= C.MIN_DEBT_USD)
        self.watch = sorted([c for c in cands if 0.5 <= c["hf"] < C.WATCH_HF and c["debt_usd"] >= C.MIN_DEBT_USD], key=lambda c: c["hf"])
        self.stats["tracked_positions"] = len(cands)
        for c in self.watch:
            if c["proto"] == "morpho": liq = c["ratio"] >= 0.999      # interest since lastUpdate isn't in our local math, so sim the edge
            elif c["proto"] == "moonwell": liq = c["short"] > 0
            else: liq = c["hf"] < 1.0
            if not liq: continue
            if time.time() < self.last_sim.get(c["key"], 0): continue
            self.last_sim[c["key"]] = time.time() + 4
            try: self.consider(c)
            except Exception as e:
                self.log(f"consider error {c['key']}: {str(e)[:200]}"); self.stats["errors"] += 1

    def skipped(self, c, reason):
        k = (c["key"], reason)
        if time.time() - self.skipped_logged.get(k, 0) < 600: return
        self.skipped_logged[k] = time.time(); self.stats["skip:" + reason.split("(")[0]] += 1
        self.skip.row(time=ts(), proto=c["proto"], borrower=c["acct"], market=c.get("mid", "")[:10], hf=round(c["hf"], 4), debt_usd=round(c["debt_usd"], 2), reason=reason)

    def consider(self, c):
        planner = {"morpho": self.morpho, "aave": self.aave, "moonwell": self.mw}[c["proto"]]
        plan, why = planner.plan(c)
        if plan is None: self.skipped(c, why); return
        if plan["bonus_usd"] < C.MIN_BONUS_USD: self.skipped(c, f"bonus-too-small(${plan['bonus_usd']:.2f})"); return
        r = self.sim.run(plan, 0); self.stats["sims"] += 1
        f = self.flags.setdefault(c["key"], dict(first_time=time.time(), first_time_s=ts(), first_block=self.head, best_net=-1e9, last_err="", n=0))
        f["n"] += 1
        econ = self.sim.economics(r) if r["ok"] else dict(base_usd=0, prio_wei=0, prio_usd=0, net_usd=0, revert_cost_usd=0)
        would, guard = False, ""
        if r["ok"] and econ["net_usd"] > 0:
            # re-simulate with the real minProfit and priority fee we'd put in the tx
            minp = int(r["profit"] * C.MIN_PROFIT_SHARE)
            r2 = self.sim.run(plan, minp, econ["prio_wei"]); self.stats["sims"] += 1
            if r2["ok"]:
                okg, guard = self.guard.allow(econ["revert_cost_usd"])
                would = okg
                if would: self.guard.book_send(econ["revert_cost_usd"]); self.stats["would_send"] += 1; self.stats["would_send_net_usd"] += econ["net_usd"]
                if would and self.live is not None:
                    tok = plan["profit_token"]
                    def _liq_profit(logs, _t=tok):
                        p = 0
                        for lg in logs:
                            if lg["topics"][0] == T_LIQ and lg["address"].lower() == self.live_addr:
                                p = decode(["uint256"], bytes.fromhex(lg["data"][2:]))[0]
                        return p / 10 ** self.routes.dec(_t) * self.prices.get(_t, 0), _t
                    h = self.live.try_send("liquidations", r2["data"], r2["gas"], econ["net_usd"], _liq_profit, label=f"{c['proto']} {c['acct'][:10]} {plan['route']}",
                                           size_usd=c["debt_usd"], prio_wei=econ["prio_wei"], gas_cap=C.GAS_CAP)
                    guard = ("SENT " + h) if h else "live: not sent (see live log)"
                    if h: self.stats["live_sent"] += 1
            else: r = r2
        if "healthy" in r["err"] or "HealthFactorNotBelow" in r["err"]:   # our local math was a hair early: back off 20 s
            self.last_sim[c["key"]] = time.time() + 20
        f["last_err"] = r["err"]
        if r["ok"]: f["best_net"] = max(f["best_net"], econ["net_usd"])
        self.opp.row(time=ts(), block=r.get("block") or self.head, proto=c["proto"], borrower=c["acct"], market=c.get("mid", "")[:10], hf=round(c["hf"], 4),
                     debt_usd=round(c["debt_usd"], 2), debt_token=self.sym(plan["debt_token"]), coll_token=self.sym(plan["coll_token"]), route=plan["route"],
                     est_bonus_usd=round(plan["bonus_usd"], 2), sim_ok=r["ok"], sim_err=r["err"], sim_profit_usd=round(r.get("profit_usd", 0), 2), gas=r["gas"],
                     base_cost_usd=round(econ["base_usd"], 4), prio_gwei=round(econ["prio_wei"] / 1e9, 4), prio_usd=round(econ["prio_usd"], 4),
                     net_usd=round(econ["net_usd"], 2), would_send=would, guard=guard, sim_ms=round(r["rtt"]))
        self.log(f"CANDIDATE {c['proto']} {c['acct'][:10]} hf {c['hf']:.4f} debt ${c['debt_usd']:,.0f} {self.sym(plan['coll_token'])}->{self.sym(plan['debt_token'])} "
                 f"est bonus ${plan['bonus_usd']:.2f} sim {'OK profit $%.2f net $%.2f' % (r.get('profit_usd', 0), econ['net_usd']) if r['ok'] else 'FAIL ' + r['err']}"
                 f"{' WOULD SEND' if would else ''}{' guard:' + guard if guard else ''}")

    def status(self):
        s = dict(self.stats); s.update(time=ts(), head=self.head, uptime_min=round((time.time() - self.t0) / 60, 1),
                 morpho_positions=len(self.morpho.pos), morpho_markets=len(self.morpho.markets), aave_debtors=len(self.aave.data), moonwell_debtors=len(self.mw.snap),
                 watchlist=len(getattr(self, "watch", [])), rpc_calls=self.rpc.calls, rpc_errors=self.rpc.errors, sim_calls=self.simrpc.calls,
                 guard_booked_usd=round(self.guard.spent(), 4), lowest_hf=[(c["key"][:40], round(c["hf"], 4), round(c["debt_usd"])) for c in getattr(self, "watch", [])[:8]])
        json.dump(s, open(os.path.join(D, "status.json"), "w"), indent=1)
        return s

    def run(self, minutes=None):
        self.bootstrap(); self.start_ws()
        end = time.time() + minutes * 60 if minutes else None; last = 0
        while not self.stop and (end is None or time.time() < end):
            self.oracle_evt.wait(timeout=max(0.0, 3.0 - (time.time() - last))); trig = self.oracle_evt.is_set(); self.oracle_evt.clear()
            if trig: self.stats["oracle_triggered_ticks"] += 1
            self._oracle_tick = trig
            last = time.time()
            try:
                self.drain(); self.tick(); self.evaluate()
                if time.time() - self.t_sweep > C.SWEEP["check_every_seconds"]:
                    self.t_sweep = time.time(); okc, why = self.sweep.check_config()
                    if not okc: self.log(f"sweep: inactive ({why})")
                    else: self.sweep.plan()
                if time.time() - self.t_status > 60:
                    s = self.status(); self.t_status = time.time()
                    self.log(f"status: watch {s['watchlist']} | morpho {s['morpho_positions']} aave {s['aave_debtors']} moonwell {s['moonwell_debtors']} | sims {s.get('sims',0)} would_send {s.get('would_send',0)} | actual liqs {sum(v for k,v in s.items() if k.startswith('actual_') and k[7:] in ('morpho','aave','moonwell'))} | rpc {s['rpc_calls']}")
            except Exception as e:
                self.log("tick error: " + traceback.format_exc()[-400:]); self.stats["errors"] += 1; time.sleep(2)
        self.status()

def start_thread():
    """Hook for engine.py: run the strategy in its own thread, isolated from the arb loop."""
    s = Strategy(); t = threading.Thread(target=s.run, daemon=True, name="liquidations"); t.start(); return s

if __name__ == "__main__":
    mins = float(sys.argv[1]) if len(sys.argv) > 1 else None
    Strategy().run(mins)
