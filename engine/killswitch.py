"""Pause flag shared by the dashboard and the (future) live sender. NOT imported by the engine today.
The live sender must call `if killswitch.is_paused("arbitrage"): return` before every signature."""
import json, os
_P = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "control.json")
def is_paused(strategy):
    if os.path.exists(os.path.join(os.path.dirname(_P), "STOP")): return True      # global file kill switch (see GO-LIVE.md)
    try: return bool(json.load(open(_P)).get(strategy, {}).get("paused"))
    except Exception: return False
