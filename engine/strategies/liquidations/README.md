# Liquidation strategy (Base) — DRY RUN

Part of the single engine (`engine/`). It has its own config (`liq_config.py`), its own wallet slot (`LIQ_BOT_PK`,
not read anywhere yet), its own daily loss limit (`MAX_LOSS_PER_DAY_USD = 2`) and its own kill switch
(stop the thread/process; the arb strategy is unaffected).

**Nothing in this folder reads a key, signs, sends or deploys.** The RPC client refuses send/sign methods.

## Files
| file | what |
|---|---|
| `../../../contracts/src/FlashLiquidator.sol` | the on-chain contract (Foundry). Morpho Blue via the liquidate callback (no loan); Aave V3 + Moonwell via 0% Morpho or Balancer flash loans; FlashArbV2's swap hops (`HopSwapper.sol`); minProfit guard; owner-only |
| `../../../contracts/test/FlashLiquidator.Base.t.sol` | Base fork tests: 3 real liquidations replayed at the block before + revert cases (14/14 pass) |
| `liq_config.py` | strategy config: endpoints, thresholds, priority-fee share, loss limits, profit sweep (disabled) |
| `backfill.py` | borrower set from on-chain events (Borrow/Repay/collateral/Liquidate on Morpho, Aave, all 21 Moonwell markets) |
| `tracker.py` | health from oracle prices: Morpho (position+market+oracle `price()` → local LTV math), Aave (`getUserAccountData`), Moonwell (`getAccountLiquidity` + snapshots) and the exact liquidation sizing per protocol |
| `routes.py` | collateral → debt sell routes, pools from the arb universe + discovered from Uni V3 / Pancake V3 / Aerodrome CL / Aerodrome factories; rejects thin routes |
| `sim.py` | `eth_simulateV1` of the exact calldata with FlashLiquidator injected by state override; gas, L1 fee and the priority-fee bid |
| `ledger.py` | dry-run CSVs + the strategy's own loss guard |
| `sweep.py` | profit sweep (designed, disabled) |
| `strategy.py` | the loop: websocket (protocol events + Chainlink `AnswerUpdated`) + 3 s block-driven refresh → candidates → plan → simulate → log |
| `check_replay.py` | end-to-end check: tracker → plan → calldata → simulation at the block before 3 real liquidations |

## Run
```
cd engine
../venv/bin/python strategies/liquidations/backfill.py          # once (resumable); the strategy catches up by itself
../venv/bin/python strategies/liquidations/strategy.py 150       # dry-run for 150 minutes (no arg = forever)
# or inside the engine process:  ENGINE_STRATEGIES=liquidations ../venv/bin/python engine.py
```
Output in `engine/data/liq/`: `liq.log`, `status.json` (every minute), `opportunities.csv` (every simulation),
`actual_liquidations.csv` (every real liquidation on the 3 protocols, with what we saw and when), `skipped.csv`.

## Market / collateral filters ("skip junk")
* Morpho: only markets listed in Morpho's REST Read API (`GET https://api.morpho.org/v0/blue/markets?chain_id=8453&listed=true`; note: the param is `chain_id`, `chain_ids` is ignored). The borrower set itself comes from on-chain events only.
* Loan token must have a USD price; collateral must have a route whose thinnest pool holds ≥3× what we'd sell.
* Moonwell: skip collateral markets without enough cash to redeem the seized mTokens (mWETH / mcbBTC were 100% utilised in Dec).
* Positions under $20 debt or with an estimated bonus under $0.50 are ignored.

## Known limits
* The free publicnode endpoint serves logs/archive only from block ~55.0M. Positions opened earlier that haven't been touched since are found as soon as they touch the protocol again (any repay/borrow/collateral event), or not at all. A paid RPC (or one historical backfill through a paid endpoint) closes this gap.
* Morpho markets whose oracle is a pull oracle (Pyth/RedStone pushed inside the liquidation tx) can't be seen ahead of time from on-chain state.
* Uniswap V4 pools are not used for liquidation routes yet.
* Speed: a 3 s refresh + public RPCs is far slower than the top bots (they act in 1–2 blocks of 200 ms). See the report.

## Profit sweep (designed, not active)
`liq_config.SWEEP` + `sweep.py`. Profits stay in the contract; the owner (bot wallet) calls `withdraw(token, KENZO)`
when a token's balance is above `threshold_usd`. Off unless `enabled=True` **and** `to` is set **and** the separately
typed `to_confirm_last4` matches. Allow-listed tokens only, max once per token per day, gas cap. Destination is fixed
in config (no runtime input). Hardening option before going live: redeploy with an immutable `profitReceiver`.
