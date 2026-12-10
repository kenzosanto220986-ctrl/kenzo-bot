# arb-bot — DEX arbitrage research project (Arbitrum + Base)

**Safety first:** nothing in this folder holds a private key, a wallet, or sends a
transaction. The scanner only *reads* prices. The contract only runs on a
*local copy* (fork) of Arbitrum inside Foundry tests. No real money anywhere.

## Folders
| Path | What it is |
|---|---|
| `scanner/` | Read-only price-gap scanner (Python). `config.py` = chains, tokens, DEXes, pairs. `scanner.py` = the loop. `analyze.py` = summary of what it logged. |
| `data/` | Scanner output: `gaps.csv` (every price gap, with profit after all costs), `spreads.csv` (one row per pair per scan), `pools_*.json` (pools found), `scanner.log`. |
| `contracts/` | Foundry project. `src/FlashArb.sol` = flash-loan arb contract. `test/FlashArb.t.sol` = tests on an Arbitrum fork. |
| `research/` | `mev_study.py` = public on-chain study of competing arb bots; `arbs_*.json` raw results; `REPORT.md`. |
| `venv/` | Python environment (web3 / eth_abi). |

## How the scanner decides "profitable"
For each pair (e.g. USDC/WETH) and every ordered pair of pools (buy on A, sell on B):
1. Probe with a tiny $10 trade both ways → round-trip return after **pool fees** (bps).
2. If that's positive (= a real gap), simulate real trade sizes ($100 … $200k)
   with the DEXes' own quoter contracts (V3/Pancake/Slipstream/Camelot V3),
   `getAmountOut` (Aerodrome/Camelot V2) or reserve math (Uni/Sushi V2) → includes **price impact**.
3. Subtract the **Aave V3 flash-loan fee** (read on-chain: 0.05%) and **gas**
   (current gas price × 450k gas + a small L1 data fee).
4. Write the row to `data/gaps.csv`, `profitable_after_costs = 1` if anything is left.

## How to run
```bash
cd /workspace/arb-bot
# scanner (background) — both chains; or pass "arbitrum" / "base"
nohup ./venv/bin/python scanner/scanner.py > data/scanner.log 2>&1 &
./venv/bin/python scanner/analyze.py          # summary at any time
pkill -f scanner/scanner.py                   # stop it

# contract tests on an Arbitrum fork (public RPC)
export PATH=$HOME/.foundry/bin:$PATH
cd contracts && forge test -vv
# optional: pin a block for reproducibility
FORK_BLOCK=531860678 ARB_RPC=https://arb1.arbitrum.io/rpc forge test -vv

# competitor study (public data)
BTC_USD=49870 ETH_USD=1505 BASE_BLOCKS=18000 ARB_BLOCKS=14400 ./venv/bin/python research/mev_study.py
```

## Limits (honest)
- Public RPCs: the scanner samples every ~12 s. Arbitrum makes a block every
  0.25 s and Base every ~0.2 s, so gaps that live less than a few seconds are
  mostly invisible to it — and those are exactly the ones pro bots take.
- Only direct 2-pool cycles (A→B on pool 1, B→A on pool 2). Pro bots also do
  3-4 hop cycles and Uniswap V4 pools, which this does not scan.
- Gas estimate is an approximation; the fork test measured ~620k gas for a full
  flash-loan + 2 swaps (cold storage), which on these L2s is still only cents.

---------------------------------------------------------------------------
# Phase 4 (v2): 0%-fee loans, 3-step routes, Uniswap V4, Base long-tail

| Path | What it is |
|---|---|
| `contracts/src/FlashArbV2.sol` | Borrows from **Morpho Blue** or **Balancer V2** (0% fee), runs any number of steps (2- and 3-step tested) directly in pools: Uniswap V2-style, V3-style (Uniswap/Sushi/Pancake/Aerodrome CL), Aerodrome v2, **Uniswap V4** (incl. native ETH). Reverts unless profit ≥ `minProfit`. Owner-only. |
| `contracts/src/Hops.sol` | The shared route format (`Hop`). |
| `contracts/src/QuoteHelper.sol` | Never deployed: injected into `eth_call` via state override so the scanner can price whole routes on the real chain. Caps each route at 15M gas (like a real tx). |
| `contracts/src/Simulator.sol` | Never deployed: runs the real FlashArbV2 inside `eth_call` to double-check a gap. |
| `contracts/test/FlashArbV2.Base.t.sol` | 9 fork tests on Base. Output: `data2/forge-v2-output.txt`. |
| `scanner2/discover.py` | Builds the pool list from the pools the top bots actually used (447 pools, 134 tokens). |
| `scanner2/scan.py` | Event-driven scanner: re-prices every 2/3-step loop touching any pool that swapped, **at that block**; watches factories for new pools. |
| `scanner2/replay.py` | Re-checks flagged gaps by simulating FlashArbV2 on a Base node (`eth_call` only). |
| `scanner2/analyze2.py` | Summary → `data2/summary.json`. |
| `data2/` | `gaps.csv`, `evals.csv`, `coverage.csv`, `new_pools.csv`, `replay_results.json`, `scan.log`. Earlier runs that were fooled by the "phantom" NVDAc trap are kept in `data2/pre-restart`, `phantom-run`, `phantom-run2`. |

```bash
cd /workspace/arb-bot
nohup ./venv/bin/python scanner2/scan.py > data2/scan.log 2>&1 &     # start (v1 is stopped)
./venv/bin/python scanner2/analyze2.py                               # summary
./venv/bin/python scanner2/replay.py 10                              # re-check top 10 flagged gaps
pkill -f scanner2/scan.py                                            # stop
export PATH=$HOME/.foundry/bin:$PATH; cd contracts
forge test --match-contract FlashArbV2BaseTest -vv                   # Base fork tests
```

**Lesson learned (important):** some Base pools (NVDAc tokenized-stock Uniswap V4 hook
pools) show a profit only when a simulation is given more than 16,777,216 gas, which no
real Base transaction can have (per-tx gas cap). Simulations with a realistic gas limit
show a loss. Every quote now caps gas like a real transaction.
