"""Engine settings. Practice mode (simulate only) unless env LIVE=1. All signing lives in live/sender.py and passes its safety gates."""
import os
LIVE = os.environ.get("LIVE") == "1"
DRY_RUN = not LIVE

# Free endpoints that passed our tests on 10 Dec 2026 (eth_subscribe newHeads + logs, eth_simulateV1).
WS_URLS = ["wss://base-rpc.publicnode.com", "wss://base.gateway.tenderly.co", "wss://base.drpc.org"]   # drpc free: 1 subscription per connection (logs only)
HTTP_URLS = ["https://base-rpc.publicnode.com", "https://base.drpc.org", "https://mainnet.base.org"]
SIM_URLS = ["https://base-rpc.publicnode.com", "https://base.drpc.org", "https://mainnet.base.org"]

# Sizing / decision
MIN_LOAN_USD = 5
MAX_LOAN_USD = 50_000
MIN_NET_USD = 0.001          # local estimate after gas must beat this to simulate
MAX_SIMS_PER_SEC = 8

# Sender economics (what a live tx would carry)
PRIORITY_SHARE = 0.30        # bid this share of expected profit as priority fee
MAX_PRIORITY_GWEI = 0.05     # hard cap on the priority fee per gas
GAS_CAP = 1_200_000          # hard gas limit per tx (the contract uses 380k-940k)
MIN_PROFIT_SHARE = 0.5       # minProfit (in calldata) = this share of the expected profit, so the tx reverts if the edge shrinks
GAS_EST = {2: 520_000, 3: 760_000}   # starting guesses; replaced by the median of our own simulations

# Circuit breakers (used by the live sender in GO-LIVE.md; enforced here on paper too)
MAX_LOSS_PER_TX_USD = 0.05
MAX_LOSS_PER_DAY_USD = 3.00
