"""Dry-run bookkeeping: what we would have liquidated vs who actually did, and the strategy's own loss limit."""
import csv, json, os, time, collections
from datetime import datetime
import liq_config as C
H = os.path.dirname(os.path.abspath(__file__)); D = os.path.join(H, "..", "..", C.DATA_DIR)

class Csv:
    def __init__(self, name, cols):
        fn = os.path.join(D, name); new = not os.path.exists(fn)
        self.f = open(fn, "a", newline=""); self.w = csv.DictWriter(self.f, fieldnames=cols, extrasaction="ignore")
        if new: self.w.writeheader()
    def row(self, **kw): self.w.writerow(kw); self.f.flush()

def ts(): return datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]

class LossGuard:
    """Own daily loss limit for this strategy. In dry-run every 'would send' is booked at its worst case
    (we lose the race and pay for a reverted tx); once the rolling 24 h total reaches MAX_LOSS_PER_DAY_USD the
    strategy stops sending until the window rolls."""
    def __init__(self):
        self.book = collections.deque(); self.tripped = 0
    def allow(self, worst_loss_usd):
        now = time.time()
        while self.book and now - self.book[0][0] > 86400: self.book.popleft()
        if worst_loss_usd > C.MAX_LOSS_PER_TX_USD: return False, "per-tx-loss-cap"
        if sum(x[1] for x in self.book) + worst_loss_usd > C.MAX_LOSS_PER_DAY_USD:
            self.tripped += 1; return False, "daily-loss-limit"
        return True, ""
    def book_send(self, worst_loss_usd): self.book.append((time.time(), worst_loss_usd))
    def spent(self): return sum(x[1] for x in self.book)

OPP_COLS = ["time", "block", "proto", "borrower", "market", "hf", "debt_usd", "debt_token", "coll_token", "route", "est_bonus_usd",
            "sim_ok", "sim_err", "sim_profit_usd", "gas", "base_cost_usd", "prio_gwei", "prio_usd", "net_usd", "would_send", "guard", "sim_ms"]
ACT_COLS = ["time", "block", "tx", "proto", "borrower", "market", "liquidator", "repaid_usd", "bonus_usd_est", "tracked", "we_flagged",
            "first_flag_time", "lead_s", "our_best_net_usd", "our_last_err", "verdict"]
SKIP_COLS = ["time", "proto", "borrower", "market", "hf", "debt_usd", "reason"]
