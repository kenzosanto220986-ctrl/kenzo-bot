# GO-LIVE checklist — FlashArbV2 engine on Base

Status today: **dry run only**. The engine has no signing or sending code. Everything below is
what has to happen, in order, before a single real transaction. Do not skip steps.

## Architecture decision: ONE engine, several strategy modules, ONE server
Decided by Kenzo (10 Dec 2026). Not three bots on three servers.

```
                    +-------------------- one process, one server --------------------+
 free/paid WS  ---> |  core: block + log feed -> local pool state -> simulator -> sender |
 (newHeads, logs)   |     |            |                |                              |
                    |  strategy: arb   strategy: liquidations   strategy: (next ...)   |
                    |  wallet A        wallet B                 wallet C               |
                    |  loss limit A    loss limit B             loss limit C           |
                    +-----------------------------------------------------------------+
```
- **Shared core (written once):** websocket feed, block/log handling, gas + L1-fee estimate, `eth_simulateV1` simulator,
  nonce manager, logging, kill switch. This is today's `engine.py` split into `core/` plus `strategies/arb.py`.
- **A strategy module** only answers: "given the new state, what trades do I want?" and returns `Trade(calldata, expected_profit, gas_cap)`.
  Next module: `strategies/liquidations.py` (Aave V3 / Morpho health-factor watcher + flash-loan liquidation contract).
- **Separate wallet per strategy** (`ARB_BOT_PK`, `LIQ_BOT_PK`, ...). Each is funded with its own small gas balance, so a bug in one cannot drain another.
  Each key is read from its own env var once at start (section 1 above) and held only by that strategy's signer object.
- **Separate daily loss limit per strategy** (`MAX_LOSS_PER_DAY_USD` in a per-strategy config; arb = $3, liquidations = $3 (raised from $2 by Kenzo, 10 Dec)).
  A strategy that trips its breaker stops by itself; the others keep running. A global kill switch stops all of them.
- **Why one server:** all strategies read the same chain events and the same RPC connection, so running them together costs
  about the same as running one (this engine uses ~125 MB RAM and ~10% of one CPU core). Three servers would triple the cost and the RPC load for no gain.
- **Isolation rule:** strategies never share a wallet, a nonce counter, or a loss counter. They share read-only chain state only.
- **Build order:** (1) split core/strategy, (2) live arb with tiny limits, (3) liquidation module in dry-run, (4) live liquidations.

## 0. Decide it's worth it (gate)
- [ ] Dry-run results show a positive expected value *after* a realistic win rate (see README numbers).
- [ ] Kenzo accepts the budget below as money that can be lost: **gas wallet $20–50**, server $5–7/month,
      optional paid RPC $0–49/month.

## 1. The bot wallet (key handling)
- [ ] Create a **brand-new wallet used only by the bot**. Never a wallet that holds anything else.
- [ ] It holds only gas money (start with **0.01 ETH ≈ $15** on Base; top up by hand, never automatically).
- [ ] The private key lives **only** in the environment variable `ARB_BOT_PK` on the server:
      - set it in the server's secret store (Render: *Environment → Secret*; VPS: `/etc/arb-bot.env`, `chmod 600`, owned by the bot user),
      - never in code, git, logs, screenshots, chat, or the dashboard.
- [ ] The sender reads it once at start-up and keeps only the account object:
      ```python
      import os
      from eth_account import Account
      pk = os.environ.pop("ARB_BOT_PK")          # read once, remove from the environment
      acct = Account.from_key(pk); del pk         # keep only the signer object in memory
      assert acct.address.lower() == os.environ["ARB_BOT_ADDRESS"].lower()   # guards against the wrong key
      ```
- [ ] The engine refuses to start live if `ARB_BOT_PK` is missing, if `DRY_RUN=True`, or if the wallet holds more than `MAX_WALLET_ETH` (0.05).

## 2. Deploy the contract (one time, ≈ $0.05 of gas)
- [ ] `forge test` all green on a fresh Base fork (`FlashArbV2.Base.t.sol`, 9/9).
- [ ] Deploy from the bot wallet so it becomes `owner`:
      `forge create src/FlashArbV2.sol:FlashArbV2 --rpc-url $BASE_RPC --private-key $ARB_BOT_PK --constructor-args <MORPHO> <BALANCER> <V4_POOLMANAGER> <WETH>`
      (Morpho `0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb`, Balancer `0xBA12222222228d8Ba445958a75a0704d566BF2C8`,
       PoolManager `0x498581fF718922c3f8e6A244956aF099B2652b2b`, WETH `0x4200000000000000000000000000000000000006`).
- [ ] Verify the source on Basescan. Record the address in `config.py` (`BOT_ADDRESS`).
- [ ] Smoke test: send one `execute` that must revert (unprofitable route) — confirms owner + lender wiring. Cost < $0.01.
- [ ] The contract never holds a balance: run `withdraw(token, owner)` daily for any profit tokens.

## 3. Circuit breakers (all enforced in the sender, before signing)
| Breaker | Setting | What happens |
|---|---|---|
| Max loss per tx | `MAX_LOSS_PER_TX_USD = 0.05` | A tx is only signed if `gas_limit × (base + priority) + L1 fee ≤ $0.05`. Reverts can never cost more. |
| Hard gas cap | `GAS_CAP = 1,200,000` | Gas limit on every tx; the contract needs 0.31–0.94M. |
| Priority fee cap | `MAX_PRIORITY_GWEI = 0.05`, bid = `PRIORITY_SHARE` (30%) of expected profit | Never overbid the prize. |
| `minProfit` in calldata | 50% of expected profit | Contract reverts if the gap shrank; you only lose gas. |
| Max loss per day | `MAX_LOSS_PER_DAY_USD = 3.00` (realised: gas spent incl. reverts − profit, per Athens calendar day) | That strategy pauses until 00:00 Europe/Athens. |
| Failure streak | 50 reverts in a row, or revert rate > 90% over 1 h | Pause 1 h, alert. |
| Wallet floor | balance < 0.002 ETH | Stop (don't top up automatically). |
| Stale state | no new block for 5 s, or local-vs-chain accuracy check fails | Stop sending until resynced. |
| Rate limit | max 3 txs per block, max 1 tx per cycle per block | Prevents runaway spam bugs. |

## 4. Kill switch (any one stops all sending within one block)
1. **File flag:** `touch /var/run/arb-bot/STOP` (or set env `ARB_KILL=1` on Render and restart). The sender checks before every signature.
2. **Service stop:** `systemctl stop arb-bot` (VPS) / *Suspend service* (Render dashboard). Works from a phone.
3. **On-chain:** move all ETH out of the bot wallet with any wallet app → no tx can pay gas. The contract holds nothing, so there is nothing to rescue.
- [ ] Test all three kill switches once before going live.

## 5. Go-live sequence
- [ ] Week 1: live with `PRIORITY_SHARE = 0.3`, `MAX_LOSS_PER_DAY_USD = 1`, only 2-step + 3-step cycles that the dry run showed profitable ≥ 3 times.
- [ ] Log every tx: hash, block, position, gas, priority fee, profit/loss. Compare with the dry-run prediction daily.
- [ ] Only raise limits after 7 days of net-positive P&L.
