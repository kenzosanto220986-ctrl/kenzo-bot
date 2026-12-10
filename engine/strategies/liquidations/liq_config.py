"""Liquidation strategy config — separate from the arb strategy's config (engine/config.py).
Practice mode unless env LIVE=1; sending goes only through engine/live/sender.py and its safety gates."""
import os
DRY_RUN = os.environ.get("LIVE") != "1"
STRATEGY = "liquidations"

# --- chain / RPC (read-only). Shares the free endpoints with the arb strategy, so keep load modest.
WS_URLS = ["wss://base-rpc.publicnode.com", "wss://base.gateway.tenderly.co"]
HTTP_URLS = ["https://base-rpc.publicnode.com"]
SIM_URLS = ["https://base-rpc.publicnode.com", "https://mainnet.base.org"]
RPC_MIN_INTERVAL = 0.12          # seconds between our HTTP calls (~8/s max, typical ~2/s)

# --- protocols (Base)
MORPHO = "0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb"
BALANCER = "0xBA12222222228d8Ba445958a75a0704d566BF2C8"
AAVE_POOL = "0xA238Dd80C259a72e81d7e4664a9801593F98d1c5"
AAVE_ORACLE = "0x2Cc0Fc26eD4563A5ce5e8bdcfe1A2878676Ae156"
MOONWELL_COMPTROLLER = "0xfBb21d0380beE3312B33c4353c8936a0F13EF26C"
# Moonwell markets whose Borrow events seed the borrower set (max 8 so one getLogs covers all protocols)
MOONWELL_MARKETS = {
    "mUSDC": "0xEdc817A28E8B93B03976FBd4a3dDBc9f7D176c22", "mWETH": "0x628ff693426583D9a7FB391E54366292F509D457",
    "mcbBTC": "0xF877ACaFA28c19b96727966690b2f44d35aD5976", "mEURC": "0xb682c840B5F4FC58B20769E691A6fa1305A501a2",
    "mUSDS": "0xb6419c6C2e60c4025D6D06eE4F913ce89425a357", "mAERO": "0x73902f619CEB9B31FD8EFecf435CbDf89E369Ba6",
    "mcbETH": "0x3bf93770f2d4a794c3d9EBEfBAeBAE2a8f09A5E5", "mwstETH": "0x627Fe393Bc6EdDA28e99AE648fD6fF362514304b",
}
V4_PM = "0x498581fF718922c3f8e6A244956aF099B2652b2b"
WETH = "0x4200000000000000000000000000000000000006"
USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
BACKFILL_FROM_BLOCK = 55_000_000  # publicnode free tier serves logs/archive only from here (~block 55.0M); older positions are picked up when they next touch the protocol
BACKFILL_STEP = 50_000           # publicnode max getLogs range

# --- what we are willing to liquidate ("skip junk")
MORPHO_REQUIRE_LISTED = True     # Morpho market must be listed in Morpho's REST Read API (GET /v0/blue/markets?listed=true)
# Collateral we can sell: token -> list of candidate routes to each loan token (built in routes.py from these pools).
# Only tokens with deep on-chain liquidity. Anything else is skipped.
SELLABLE = ["WETH", "cbBTC", "cbETH", "wstETH", "USDC", "EURC", "weETH", "AERO", "cbXRP"]
MIN_DEBT_USD = 20                # ignore dust: gas + priority would eat it
MIN_BONUS_USD = 0.50
MAX_PRICE_IMPACT = 0.02          # skip if selling the collateral costs > 2% vs oracle value
WATCH_HF = 1.10                  # positions under this are re-checked on every oracle update / every refresh
REFRESH_EVERY_BLOCKS = 10        # ~2 s backstop refresh of oracle prices + watchlist
FULL_RESCAN_SECONDS = 600        # full health rescan of every tracked borrower

# --- sender economics (what a live tx would carry)
PRIORITY_SHARE_OF_BONUS = 0.20   # bid this share of the expected net bonus as total priority fee
MAX_PRIORITY_GWEI = 5.0          # hard cap per gas (crash days saw median 0.33, mean 26 gwei)
GAS_CAP = 3_000_000              # Moonwell liquidation uses ~2.65M, Aave ~0.66M, Morpho ~0.42M (fork tests)
MIN_PROFIT_SHARE = 0.5           # minProfit in calldata = this share of the simulated profit

# --- circuit breakers (own limits, independent of the arb strategy)
MAX_LOSS_PER_TX_USD = 0.25
MAX_LOSS_PER_DAY_USD = 3.00      # realised gas spent - profit, rolling 24 h; strategy stops itself
MAX_TX_PER_BLOCK = 2

# --- dry-run bookkeeping
DRY_RUN_CONTRACT = "0x00000000000000000000000000000000000117ad"  # FlashLiquidator injected by state override in simulations
DRY_RUN_OWNER = "0x0000000000000000000000000000000000005151"     # owner baked into the injected test bytecode
DATA_DIR = "data/liq"            # relative to engine/

# --- profit sweep (DESIGNED, NOT ACTIVE). See README.md "Profit sweep".
SWEEP = {
    "enabled": False,            # must stay False until Kenzo gives the address AND says go
    "to": None,                  # Kenzo's main wallet (checksummed) — to be provided later
    "to_confirm_last4": None,    # second, independent entry of the last 4 hex chars, must match "to"
    "threshold_usd": 50.0,       # sweep a token once the contract holds at least this much of it
    "tokens": ["USDC", "WETH", "EURC"],
    "check_every_seconds": 3600,
    "max_gas_usd": 0.05,         # never spend more than this on one sweep tx
    "min_hours_between": 24,     # at most one sweep per token per day
}
