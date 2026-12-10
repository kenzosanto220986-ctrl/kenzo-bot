# LIVE status (went live 10 Dec 2026, ~14:57 Athens)

| Item | Value |
|---|---|
| Bot wallet (owner of both contracts) | `0x43c15F28D0648772818f6E9F4A020cABCc245dDe` |
| Profit receiver (immutable in both contracts) | `0xd7027521013aA8bE4d8c822AB16d0Ae03605e07f` (Kenzo's Tangem) |
| FlashArbV2 | `0x04bc8f6e0f2e7d7eddcb61dc67af5cf69bce0781` — deploy tx `0x2fe31fa3f2cb0fd4bb949ca83529e7ceb904c660e0c153a1dddb1fd24469ef58` |
| FlashLiquidator | `0x6fd85822a156081d0077676d51634d831abd83fa` — deploy tx `0x620f45b8a0c6c81cf7b04cebe5650dbdf65c0198735a212d5ab3109c7aa215b9` |
| Source verification | Sourcify exact match (both) |
| Render service | `kenzo-bot-li3j` (srv-dcda2sjl550s73co70i0), Starter, Virginia, 1 GB disk at /var/data — https://kenzo-bot-li3j.onrender.com |
| Code | https://github.com/kenzosanto220986-ctrl/kenzo-bot (public, no secrets) |
| Secrets | Render env vars only: `ARB_BOT_PK`, `DASHBOARD_PASSWORD` |

## Safety gates (engine/live/sender.py, checked before every signature)
1. Single instance: flock + host lease on the disk; Render never runs two copies of a service with a disk.
2. Kill switch: dashboard toggle (`data/control.json`) or a `data/STOP` file.
3. Global hard stop: wallet < 0.045 ETH pauses everything.
4. Daily loss limit $3 per strategy (gas incl. reverts − profit, per Athens day); when hit, paused until 00:00 Athens. Restart-proof (rebuilt from `live_trades.csv`).
5. One tx in flight at a time; max 40 tx/hour per strategy; 8 reverts in a row -> 30 min pause.
6. Priority fee <= 30% (arb) / 20% (liq) of expected profit and <= 0.05 / 5 gwei; shrunk so a revert never costs more than $0.05 (arb) / $0.25 (liq).
7. `eth_simulateV1` of the exact tx from the bot wallet to the real contract at the latest block; send only if profit − gas − L1 fee >= $0.002.
8. Profits accumulate in the contracts; `sweep(token)` (owner only) can pay only the fixed receiver. Auto-sweep when >= $5 of a token has built up.

## Turn it off
- Phone: dashboard -> Kill switch toggle (pauses both before the next signature).
- Render dashboard: Suspend service (stops everything; the disk keeps history).
- Back to practice: set env `LIVE=0` and redeploy.
