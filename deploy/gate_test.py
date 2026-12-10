import json, os, sys, tempfile
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
os.environ["LIVE"] = "1"; os.environ["ARB_BOT_PK"] = json.load(open(f"{ROOT}/secrets/arb_bot_wallet.json"))["private_key"]
sys.path[:0] = [f"{ROOT}/engine"]
from live import sender as S
import killswitch
S.D = tempfile.mkdtemp(); killswitch._P = os.path.join(S.D, "control.json")
s = S.get(lambda m: None); s.register("arbitrage", 3.0, 0.05, 0.3, 0.05); s.register("liquidations", 3.0, 0.25, 0.2, 5.0)
print("normal:", repr(s.gate("arbitrage")))
open(os.path.join(S.D, "STOP"), "w").close(); print("STOP file:", s.gate("arbitrage")); os.remove(os.path.join(S.D, "STOP"))
json.dump({"liquidations": {"paused": True}}, open(killswitch._P, "w")); print("dashboard toggle liq:", s.gate("liquidations"), "| arb:", repr(s.gate("arbitrage"))); os.remove(killswitch._P)
s.strats["arbitrage"]["pnl_today"] = -3.01; print("loss limit:", s.gate("arbitrage"), "| liq:", repr(s.gate("liquidations"))); s.strats["arbitrage"]["pnl_today"] = 0
s.floor_hit = True; print("wallet floor:", s.gate("liquidations")); s.floor_hit = False
s.strats["arbitrage"]["day"] = "2000-01-01"; s.strats["arbitrage"]["pnl_today"] = -9; print("new Athens day resets:", repr(s.gate("arbitrage")))
