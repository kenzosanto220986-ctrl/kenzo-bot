# Infrastructure assessment (prices read from the providers' own pages on 10 Dec 2026)

## 1. Flashblocks: gone
Base retired Flashblocks in the "Denim" upgrade (Base Mainnet 5 Nov 2026; the `wss://mainnet.flashblocks.base.org/ws` stream was shut down 19 Nov 2026).
Source: https://docs.base.org/base-chain/flashblocks/apps. Base now builds a **full canonical block every 200 ms**, so ordinary
`eth_subscribe("newHeads")` / `("logs")` already give ~200 ms updates. We measured 5.0 heads/s on three free websockets.
`wss://mainnet-preconf.base.org` rejected our subscription ("rejected due to request filter settings"). Nothing to buy here.

## 2. What our feed costs on metered providers (measured, 20 s sample, 10 Dec)
Our engine needs 5 heads/s (1,846 B each) + all Swap/Sync/Mint/Burn/pool-creation logs on Base: 58 logs/s (1,049 B each) = 70 KB/s.
Limited to our own 450 pools it is still 35 KB/s.
| Provider | Verified plan prices | What the WS feed would cost |
|---|---|---|
| Alchemy (alchemy.com/pricing) | Free: 30M CU/month, 15 req/s. Pay-as-you-go: $0.50 per 1M CU (first 300M), $0.45 after, 300 req/s. WS billed **0.04 CU per byte** (alchemy.com/support/how-are-websockets-priced) | heads only $15.9/day (~$477/mo); our pools' logs ~$60/day; all logs ~$105/day. Free tier lasts about 1 day. **Not affordable for WS.** HTTP is cheap: `eth_simulateV1` and `eth_sendRawTransaction` are 40 CU each (alchemy.com/docs/reference/compute-unit-costs) = $0.00002 per call |
| QuickNode (quicknode.com/pricing) | Free trial 10M credits, 1 month. 80M credits $49/mo ($34 billed yearly); 450M credits $249/mo ($212 yearly); 950M credits $499/mo ($424 yearly). Plan-to-credit mapping read from a flattened table. | per-message WS credit cost not verified |
| Ankr (ankr.com/rpc/pricing) | Free tier 30 req/s. Pay-as-you-go from $10. WSS: $0.01 per 1,000 messages received (as the page's WebSockets table reads) | 63 msg/s = 5.4M msg/day = ~$54/day |
| dRPC (drpc.org/pricing) | Free: public nodes, 50M CU, 25 RPS. Pro $49/mo (163M CU, 300 RPS). Scale $199/mo (664M CU, 600 RPS). Pay-as-you-go $0.30 per 1M CU | free WS works for logs (1 subscription per connection) |

## 3. Would paying help? Honest answer: not for detection, maybe later for sending
- Detection is not the bottleneck. Free websockets already deliver 5 blocks/s. Event -> decision took **18 ms median** (56 ms p90) and
  `eth_simulateV1` took 30 ms. Faster feed cannot change a race that is decided by who is in the sequencer's next 200 ms block.
- What free costs us: reliability. The dRPC socket dropped ~80 times in one hour (1 subscription per connection); we run three sockets and take the first arrival.
- What matters in a race: (1) distance to the sequencer (Base has one sequencer, no public mempool; block `N+1` is built from a frozen snapshot of the pool, ordered by priority fee),
  (2) the priority fee. In our test the first transaction to touch the same pools in the next block paid a median 0.036 gwei (p90 0.82) versus the 0.0016 gwei our 30% rule bids.
- Recommendation: **do not buy a paid RPC now.** Add one free Alchemy key (30M CU/month) as an HTTP-only fallback for simulate/send. Revisit only after
  2 weeks of live results: if the bot wins races but loses on landing speed, test a paid sender endpoint (e.g. bloXroute's Base endpoint, which they benchmark; pricing not verified).
- Running our own Base node (8+ cores, 32-64 GB RAM, NVMe per docs.base.org performance guide) would cost more per month than the bot is likely to earn.

## 4. Where to run it 24/7: small VPS vs Render background worker
| | Hetzner Cloud CPX11, Ashburn (VPS) | Render Background Worker, Virginia |
|---|---|---|
| Price (verified) | EUR 17.99/month excl. VAT, 2 vCPU AMD, 2 GB RAM, 40 GB NVMe, 1 TB traffic (hetzner.com/cloud/regular-performance; some plans show an "unavailable" banner, check stock at checkout) | Starter: **$7/month**, <1 CPU, 512 MB. Standard: $25/month, 1 CPU, 2 GB. Hobby workspace $0 (render.com/pricing) |
| Fit | Plenty (engine uses ~125 MB RAM, ~10% of one core) | Starter is enough today; Standard if 3 strategies |
| Location | Ashburn VA (US east) | Virginia (render.com/docs/regions) |
| Setup effort | You or I must install Python, systemd, firewall, updates | Push code, set env vars in dashboard; I can deploy it with the Render connector |
| Secrets | `/etc/arb-bot.env` chmod 600 | Render secret env vars (key never in git) |
| Kill switch | `systemctl stop`, STOP file, SSH | "Suspend service" in the dashboard (works from a phone), env flag |
| Restarts | Only when you choose | Every deploy restarts the worker (state reload ~20 s) |
| Risk | You maintain the OS | Shared CPU may throttle at 0.5 CPU; no control of exact data-centre |

**Pick: Render Background Worker, Virginia region, Starter ($7/month)** *(superseded by section 5: a Background Worker cannot serve a web page, so engine + dashboard run as one Web Service at the same $7)* — https://render.com/pricing — upgrade to Standard ($25) when a second strategy goes live.
Reason: the bot's expected profit is a few dollars a day, so a $7 box with a phone-reachable suspend button beats a EUR 17.99 server you must patch.
Fallback if Render's CPU or latency proves too weak: Hetzner CPX11 in Ashburn, https://www.hetzner.com/cloud/regular-performance.
Where the sequencer physically sits is not published; northern Virginia is the usual test location, so measure `eth_sendRawTransaction` time-to-first-byte
from both hosts before paying for more.

## 5. Phone dashboard: how it is hosted (added 10 Dec 2026, supersedes the Background Worker pick)
**Problem.** Kenzo wants an installable phone app (PWA) showing everything the bots do. A Render *Background Worker* has no public URL, so it cannot serve it.
**Choice: one Render *Web Service*, one start command, two parts in the same container.**
`python engine/dashboard/run.py` (a) starts the dry-run engine (with the liquidations strategy, `ENGINE_STRATEGIES=liquidations`) as a supervised child that restarts itself on a crash (back-off 5 s to 2 min),
and (b) serves a small FastAPI app that **only reads the engine's own output files** (`engine/data/*.csv|json|log`, `engine/data/liq/*`). No database, no second service, no engine code changes.
Rejected: two services (a separate web service cannot read the worker's local files without adding a database or a disk-sharing hack); a database (extra cost and moving parts for no benefit at this volume).
| Item | Value |
|---|---|
| Service | Web Service, Starter, Virginia, `render.yaml` at the repo root (`/healthz` health check) |
| Cost | **$7/month** (Starter) + **~$0.25/month** for a 1 GB persistent disk = **~$7.25/month**, the same as the old worker plus the disk. Hobby workspace $0. (render.com/pricing, as read in section 4) |
| Persistence | Render wipes the normal filesystem on each deploy. `run.py` symlinks `engine/data` to the disk (`/var/data/engine-data`) at start-up, so trade history and P&L survive deploys. Nothing in the engine changes. |
| Memory | Measured locally: engine ~145 MB + liquidations ~157 MB + dashboard ~70 MB = ~370 MB of the 512 MB Starter limit. If Render reports out-of-memory, move to Standard ($25, 2 GB). |
| Login | One password in env var `DASHBOARD_PASSWORD` (set it in Render's dashboard, `sync: false`, never in git). Login page, HttpOnly SameSite=Lax cookie (Secure over https), 30-day session, 5 wrong tries per 10 min per IP then locked. Every `/api/*` route needs the cookie. Only the PWA shell files (icons, css, js, manifest) and `/healthz` are public. |
| Read-only | No endpoint can sign, send or move funds, and the dashboard process never opens any key file. The wallet balance is a public `eth_getBalance` call to https://mainnet.base.org. |
| Kill switch | `POST /api/control` writes `engine/data/control.json` (`{"arbitrage":{"paused":true}}`). It is **disabled** (HTTP 409, greyed toggle) while `KILLSWITCH_ENABLED` is not `1`, because the dry-run engine does not read the flag and there is nothing live to pause. When the live sender is built it must call `killswitch.is_paused(name)` (`engine/killswitch.py`, already written, not wired) before every signature; then set `KILLSWITCH_ENABLED=1`. A `data/STOP` file also counts as paused. For a hard stop today use Render's "Suspend service". |
| PWA | `manifest.json`, icons (192, 512, maskable, apple-touch), service worker that caches only the static shell (never data or pages). iPhone: Safari > Share > Add to Home Screen. Android: Chrome > Install app. |
| Files | `engine/dashboard/{app.py,data.py,run.py,make_icons.py,shoot.py,static/*}`, `engine/killswitch.py`, `engine/requirements.txt`, `render.yaml`, `.gitignore` (excludes `secrets/`, `venv/`, `engine/data/`) |
| Local run | `venv/bin/python engine/dashboard/run.py --no-engine` (dashboard only, engine already running) then http://localhost:8000 . Password: `secrets/dashboard_password.txt` (local fallback when the env var is unset). |
| Going live later | The Trades tab already renders a Basescan link when a trade has a `tx` hash. `data.py` sets `tx=None` today (practice). When the live sender exists it must write the tx hash into its ledger and `data.py` must read it (a small change in `_arb_trades` / `_liq_trades`); also set `ENGINE_LIVE=1` so the banner shows LIVE. |
**What is still needed to deploy (not done, awaiting Kenzo's go-ahead):** (1) put the repo (without `secrets/`) on GitHub or similar, (2) create the Render service from `render.yaml`, (3) set `DASHBOARD_PASSWORD` in Render, (4) open the https URL on the phone and Add to Home Screen. Practice history starts empty on Render unless `engine/data` is copied to the disk.
