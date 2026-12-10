"use strict";
// Kenzo Bot dashboard. Read-only: it only GETs data. The one POST is the (currently disabled) pause flag.
const $ = (s, r = document) => r.querySelector(s);
function h(tag, attrs, ...kids) {
  const e = document.createElementNS(attrs && attrs.svg ? "http://www.w3.org/2000/svg" : "http://www.w3.org/1999/xhtml", tag);
  for (const [k, v] of Object.entries(attrs || {})) { if (k === "svg" || v == null) continue; if (k === "class") e.setAttribute("class", v); else if (k.startsWith("on")) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v); }
  for (const c of kids.flat()) if (c != null && c !== false) e.append(c.nodeType ? c : document.createTextNode(c));
  return e;
}
const S = (tag, attrs, ...kids) => h(tag, Object.assign({ svg: 1 }, attrs), ...kids);
const ATH = "Europe/Athens";
const fmtT = ts => new Intl.DateTimeFormat("en-GB", { timeZone: ATH, hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(new Date(ts * 1000));
const fmtDT = ts => new Intl.DateTimeFormat("en-GB", { timeZone: ATH, day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(new Date(ts * 1000));
const usd = (v, d = 2) => (v < 0 ? "-$" : "$") + Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
const sgn = v => v > 0 ? "pos" : v < 0 ? "neg" : "mut";
const pct = v => (v * 100).toFixed(1) + "%";
const ago = s => s < 90 ? Math.round(s) + "s ago" : s < 5400 ? Math.round(s / 60) + " min ago" : Math.round(s / 3600) + " h ago";

const ICON = {
  home: "M3 11l9-8 9 8M5 10v10h14V10", trades: "M4 7h16M4 12h16M4 17h10", feed: "M4 12h4l3-8 4 16 3-8h2", how: "M12 22a10 10 0 100-20 10 10 0 000 20zM9.5 9a2.5 2.5 0 115 0c0 2-2.5 2-2.5 4M12 17h.01"
};
const TABS = [["home", "Home"], ["trades", "Trades"], ["feed", "Feed"], ["how", "How it works"]];
let tab = location.hash.slice(1) || "home", strat = "arbitrage", chartStrat = "arbitrage", cache = {};
if (!TABS.some(t => t[0] === tab)) tab = "home";

function nav() {
  const n = $("#nav"); n.replaceChildren(...TABS.map(([k, label]) =>
    h("button", { class: k === tab ? "on" : "", onclick: () => { tab = k; location.hash = k; nav(); render(); window.scrollTo(0, 0); } },
      S("svg", { viewBox: "0 0 24 24" }, S("path", { d: ICON[k] })), label)));
}

function gauge(used, limit) {
  const f = Math.max(0, Math.min(1, used / limit)), L = 126, col = f < .5 ? "#22c55e" : f < .85 ? "#FF6B00" : "#ef4444";
  return S("svg", { viewBox: "0 0 100 60" },
    S("path", { d: "M10 52 A40 40 0 0 1 90 52", fill: "none", stroke: "#232325", "stroke-width": 9, "stroke-linecap": "round" }),
    S("path", { d: "M10 52 A40 40 0 0 1 90 52", fill: "none", stroke: col, "stroke-width": 9, "stroke-linecap": "round", "stroke-dasharray": `${f * L} ${L}` }),
    S("text", { x: 50, y: 46, "text-anchor": "middle", fill: "#fff", "font-size": 15, "font-weight": 900 }, usd(used)),
    S("text", { x: 50, y: 58, "text-anchor": "middle", fill: "#9ca3af", "font-size": 7 }, "OF " + usd(limit) + " LIMIT"));
}

function chart(pts, late) {
  const W = 340, H = 160, P = 8;
  if (!pts.length) return h("div", { class: "empty" }, "No data yet.");
  const all = pts.concat(late || []); let lo = Math.min(0, ...all.map(p => p[1])), hi = Math.max(0.01, ...all.map(p => p[1]));
  const x0 = pts[0][0], x1 = pts[pts.length - 1][0] || x0 + 1, X = t => P + (t - x0) / Math.max(1, x1 - x0) * (W - 2 * P), Y = v => H - P - 14 - (v - lo) / (hi - lo) * (H - 2 * P - 14);
  const line = (a, col, dash) => S("path", { d: a.map((p, i) => (i ? "L" : "M") + X(p[0]).toFixed(1) + " " + Y(p[1]).toFixed(1)).join(" "), fill: "none", stroke: col, "stroke-width": 2.2, "stroke-linejoin": "round", "stroke-dasharray": dash || "" });
  const el = S("svg", { viewBox: `0 0 ${W} ${H}`, width: "100%" },
    S("line", { x1: P, x2: W - P, y1: Y(0), y2: Y(0), stroke: "#3a3a3d", "stroke-dasharray": "3 3" }),
    S("text", { x: P, y: Y(0) - 3, fill: "#6b7280", "font-size": 8 }, "$0"),
    S("text", { x: W - P, y: Y(hi) + 9, fill: "#9ca3af", "font-size": 9, "text-anchor": "end" }, usd(hi, 2)),
    late && late.length ? line(late, "#9ca3af", "4 3") : null, line(pts, "#FF6B00"),
    S("text", { x: P, y: H - 2, fill: "#6b7280", "font-size": 8 }, fmtT(x0)), S("text", { x: W - P, y: H - 2, fill: "#6b7280", "font-size": 8, "text-anchor": "end" }, fmtT(x1)));
  return el;
}

function stratCard(k, s) {
  const mode = s.mode, run = s.status;
  const pillRun = h("span", { class: "pill " + (run === "RUNNING" ? "gn" : run === "PAUSED" ? "or" : "rd") }, run);
  const ex = s.extra;
  return h("div", { class: "card" },
    h("div", { class: "row" }, h("h3", { style: "font-size:17px" }, s.title), h("div", {}, h("span", { class: "pill " + (mode === "LIVE" ? "gn" : "or") }, mode), " ", pillRun)),
    s.pause_reason ? h("p", { class: "small neg" }, "Paused: " + s.pause_reason) : null,
    h("div", { class: "lbl", style: "margin-top:14px" }, "Today's profit / loss"),
    h("div", { class: "big " + sgn(s.pnl_today) }, usd(s.pnl_today, 4 > Math.abs(s.pnl_today) * 100 ? 4 : 2)),
    h("div", { class: "gauge" }, gauge(s.loss_used, s.loss_limit), h("div", { class: "small" }, h("b", { style: "color:#fff" }, "LOSS LIMIT"), h("br"), "Money lost today vs the " + usd(s.loss_limit) + " a day we allow. At the limit the strategy stops itself.")),
    h("div", { class: "grid" },
      h("div", {}, h("span", { class: "lbl" }, "Total P&L"), h("b", { class: sgn(s.pnl_total) }, usd(s.pnl_total, Math.abs(s.pnl_total) < 1 ? 4 : 2))),
      h("div", {}, h("span", { class: "lbl" }, "Gas spent"), h("b", {}, usd(s.gas_total, 3))),
      h("div", {}, h("span", { class: "lbl" }, "Win rate"), h("b", {}, pct(s.win_rate))),
      h("div", {}, h("span", { class: "lbl" }, "Attempts"), h("b", {}, s.attempts.toLocaleString())),
      h("div", {}, h("span", { class: "lbl" }, "Wins"), h("b", { class: "pos" }, s.wins.toLocaleString())),
      h("div", {}, h("span", { class: "lbl" }, "Reverts"), h("b", { class: "mut" }, s.reverts.toLocaleString()))),
    k === "arbitrage" && mode !== "LIVE" ? h("p", { class: "small" }, "If every trade had landed one block (0.2 s) late: ", h("b", { class: sgn(s.late_total) }, usd(s.late_total)), " in total. That is the realistic gap between a perfect run and a slow one.") : null,
    ex ? h("p", { class: "small" }, `Watching ${(ex.positions || 0).toLocaleString()} loans on Aave, Morpho and Moonwell (${ex.watchlist || 0} close to the edge). Lowest health factor ${ex.lowest_hf && ex.lowest_hf[0] != null ? ex.lowest_hf[0] : "?"} (below 1 = can be liquidated). Real liquidations seen by others: ${ex.actual}.`) : null,
    mode === "LIVE" ? h("p", { class: "small" }, "LIVE: real transactions from the bot wallet. Every one passed an exact test on the real chain first. ",
        s.practice ? `Practice before going live: ${usd(s.practice.pnl_total)} over ${s.practice.attempts.toLocaleString()} tests.` : "")
      : h("p", { class: "small" }, "Practice mode: numbers come from simulating each trade on the real chain. No money moved."));
}

function homeView(st) {
  const w = st.wallet, a = st.strategies;
  const c = a[chartStrat];
  const kill = st.control.enabled;
  return h("div", {},
    h("div", { class: "card hot" }, h("div", { class: "lbl" }, "Bot wallet · Base"),
      h("div", { class: "big" }, w.eth != null ? w.eth.toFixed(5) + " ETH" : (w.err ? "unavailable" : "…")),
      h("p", { class: "small", style: "word-break:break-all" }, w.address), h("a", { href: w.link, target: "_blank", rel: "noopener" }, "VIEW ON BASESCAN ↗"),
      w.err ? h("p", { class: "small neg" }, "Balance check failed: " + w.err) : null),
    st.livestate && st.livestate.contracts ? h("div", { class: "card" }, h("div", { class: "lbl" }, "Contracts & safety"),
      ...Object.entries(st.livestate.contracts).map(([k, ad]) => h("p", { class: "small" }, h("b", { style: "color:#fff" }, k === "arbitrage" ? "FlashArbV2: " : "FlashLiquidator: "),
        h("a", { href: "https://basescan.org/address/" + ad, target: "_blank", rel: "noopener" }, ad.slice(0, 10) + "…" + ad.slice(-6) + " ↗"))),
      h("p", { class: "small" }, h("b", { style: "color:#fff" }, "Profits can only go to: "), h("a", { href: "https://basescan.org/address/" + st.livestate.receiver, target: "_blank", rel: "noopener" }, "Kenzo's Tangem " + st.livestate.receiver.slice(0, 8) + "… ↗"), " (fixed in the contracts, cannot be changed)."),
      h("p", { class: "small" + (st.livestate.floor_hit ? " neg" : "") }, `Hard stop: everything pauses if the wallet falls below ${st.livestate.floor_eth} ETH.` + (st.livestate.floor_hit ? " ACTIVE NOW." : ""))) : null,
    stratCard("arbitrage", a.arbitrage), stratCard("liquidations", a.liquidations),
    h("h2", {}, "Profit & loss over time"),
    h("div", { class: "card" },
      h("div", { class: "seg" }, ...["arbitrage", "liquidations"].map(k => h("button", { class: k === chartStrat ? "on" : "", onclick: () => { chartStrat = k; render(); } }, k))),
      chart(c.series, c.series_late), 
      h("p", { class: "small" }, h("b", { style: "color:#FF6B00" }, "— Orange: "), "if we were first every time. ", chartStrat === "arbitrage" ? [h("b", { style: "color:#9ca3af" }, "- - Gray: "), "if we were one block late."] : "Liquidations: no profitable practice trade has been found yet, so the line stays flat.")),
    h("h2", {}, "Kill switch"),
    h("div", { class: "card" }, h("div", { class: "row" }, h("div", {}, h("b", {}, "PAUSE ALL STRATEGIES"), h("div", { class: "small" }, kill ? "Tap to pause or resume both strategies. Checked before every transaction is signed. The app still cannot move funds." : "Disabled: the engine is in practice mode and does not read this flag yet. It switches on when the live sender is added. The bot cannot move funds from this app.")),
      h("div", { class: "switch" + (kill ? " live" : "") + (Object.values(st.control.flags).some(f => f.paused) ? " on" : ""), role: "switch", "aria-disabled": String(!kill), onclick: kill ? togglePause : null }))));
}
async function togglePause() {
  const flags = cache.state.control.flags, paused = !Object.values(flags).some(f => f.paused);
  for (const k of ["arbitrage", "liquidations"]) await fetch("/api/control", { method: "POST", headers: { "Content-Type": "application/json", "X-Requested-With": "kb-dashboard" }, body: JSON.stringify({ strategy: k, paused }) });
  load();
}

function tradesView() {
  const t = cache.trades && cache.trades[strat];
  const n = cache.state.strategies[strat];
  return h("div", {}, h("div", { class: "seg" }, ...["arbitrage", "liquidations"].map(k => h("button", { class: k === strat ? "on" : "", onclick: () => { strat = k; load(); render(); } }, k))),
    h("p", { class: "small" }, "One row per block: the best trade that could have run. Times are Athens time. ", n.mode === "PRACTICE" ? "Practice trades have no transaction, so there is no Basescan link yet." : "Real transactions come first, with a Basescan link. Older practice trades follow."),
    !t ? h("div", { class: "empty" }, "Loading…") : !t.length ? h("div", { class: "empty" }, strat === "liquidations" ? `No profitable practice liquidation yet. ${n.attempts} candidates were tested on the real chain; all turned out healthy at the moment of the test.` : "No trades yet.")
      : h("div", { class: "card" }, ...t.map(x => h("div", { class: "tr" },
        h("div", { class: "row" }, h("span", { class: "t" }, fmtDT(x.t) + " · block " + x.block), h("b", { class: sgn(x.net) }, (x.net >= 0 ? "+" : "") + usd(x.net, 4))),
        h("div", { class: "rt" }, x.route), h("div", { class: "small" }, x.via),
        h("div", { class: "small" }, `Size ${usd(x.size, 0)} · gas ${usd(x.gas, 4)} (${x.gas_units.toLocaleString()} units)` + (strat === "arbitrage" && !x.live ? ` · one block later: ${usd(x.late, 4)}${x.still_there ? "" : " (gap gone)"}` : "")),
        x.tx ? h("a", { href: "https://basescan.org/tx/" + x.tx, target: "_blank", rel: "noopener" }, "TX ON BASESCAN ↗") : h("span", { class: "pill" }, "Practice · no tx")))));
}

function feedView() {
  let ev = cache.feed;
  if (ev) { const seen = new Map(); ev.forEach(e => { const k = e.who + e.text.replace(/[0-9.]+/g, "#"); if (seen.has(k)) seen.get(k).n++; else seen.set(k, Object.assign({ n: 1 }, e)); }); ev = [...seen.values()]; }
  return h("div", {}, h("p", { class: "small" }, "What the bots are seeing and deciding, in plain English. Newest first. Updates every few seconds."),
    !ev ? h("div", { class: "empty" }, "Loading…") : h("div", { class: "card" }, ...ev.map(e => h("div", { class: "ev" }, h("i", { class: e.kind }),
      h("div", {}, h("div", { class: "t" }, e.hhmm + " · ", h("span", { class: "w" }, e.who)), h("div", {}, e.text, e.n > 1 ? h("span", { class: "mut" }, " (seen " + e.n + "×)") : null))))));
}

function step(n, title, text) { return h("div", { class: "step" }, h("div", { class: "n" }, n), h("div", {}, h("b", {}, title), h("div", { class: "small" }, text))); }
function diagram() {
  const box = (x, y, w, t, sub, hot) => [S("rect", { x, y, width: w, height: 46, rx: 10, fill: hot ? "#FF6B00" : "#0e0e0f", stroke: hot ? "#FF6B00" : "#3a3a3d" }),
    S("text", { x: x + w / 2, y: y + 20, "text-anchor": "middle", fill: hot ? "#000" : "#fff", "font-size": 11, "font-weight": 900 }, t), S("text", { x: x + w / 2, y: y + 35, "text-anchor": "middle", fill: hot ? "#000" : "#9ca3af", "font-size": 8.5 }, sub)];
  const arr = (x1, y1, x2, y2, c) => S("path", { d: `M${x1} ${y1} L${x2} ${y2}`, stroke: c || "#9ca3af", "stroke-width": 1.8, fill: "none", "marker-end": "url(#ah)" });
  return S("svg", { viewBox: "0 0 340 330", width: "100%" },
    S("defs", {}, S("marker", { id: "ah", markerWidth: 8, markerHeight: 8, refX: 6, refY: 4, orient: "auto" }, S("path", { d: "M0 0 L8 4 L0 8 z", fill: "#9ca3af" }))),
    box(10, 8, 150, "1 · BORROW", "$ from Morpho, fee 0%"), arr(160, 31, 180, 31), box(180, 8, 150, "2 · BUY CHEAP", "on exchange A"),
    arr(255, 54, 255, 80), box(180, 82, 150, "3 · SELL HIGHER", "on exchange B"), arr(180, 105, 160, 105),
    box(10, 82, 150, "4 · REPAY", "give the loan back"), arr(85, 128, 85, 160),
    box(10, 162, 150, "WORTH IT?", "got back more than borrowed + gas"), arr(160, 185, 190, 185, "#22c55e"), arr(85, 208, 85, 250, "#ef4444"),
    box(190, 162, 140, "5 · KEEP PROFIT", "stays in the bot", true), box(10, 252, 320, "OTHERWISE: WHOLE TRADE UNDONE", "the blockchain cancels it. Only the gas fee (~$0.005) is lost.", false),
    S("text", { x: 163, y: 178, fill: "#22c55e", "font-size": 8.5, "font-weight": 800 }, "YES"), S("text", { x: 91, y: 232, fill: "#ef4444", "font-size": 8.5, "font-weight": 800 }, "NO"));
}
function howView() {
  return h("div", {},
    h("h2", {}, "A flash loan trade, in one blink"),
    h("div", { class: "card" }, diagram(), h("p", { class: "small" }, "All of this happens inside ONE transaction, in under a second. If any step fails or the end result is not a profit, everything is undone as if it never happened.")),
    h("h2", {}, "Arbitrage"),
    h("div", { class: "card" }, step(1, "Two shops, two prices", "The same coin is sometimes a tiny bit cheaper on one exchange than another. The bot watches about 450 pools on Base."),
      step(2, "Borrow, trade, repay", "It borrows from Morpho or Balancer (0% fee), buys on the cheap exchange, sells on the dear one and repays, all in one transaction."),
      step(3, "Test first", "Before anything is sent, the exact transaction is tested on the real chain. If it would not profit after gas, it is skipped."),
      step(4, "The catch", "Other bots see the same gaps and the fastest, highest tip wins. Most gaps are gone within a block (0.2 s).")),
    h("h2", {}, "Liquidations"),
    h("div", { class: "card" }, step(1, "Loans that go bad", "On lending apps (Aave, Morpho, Moonwell) people borrow against collateral. If the collateral price drops too far, the loan becomes unsafe."),
      step(2, "We repay it for a reward", "Anyone may repay part of an unsafe loan and take the collateral plus a bonus (about 4–10%). The bot does this with a flash loan, so no capital is needed."),
      step(3, "The catch", "It needs a price crash to create work, and faster bots usually win. Quiet days mean zero trades.")),
    h("h2", {}, "How to read the numbers"),
    h("div", { class: "card" },
      h("p", { class: "small" }, h("b", { style: "color:#fff" }, "PRACTICE MODE: "), "nothing is sent. Each trade is simulated on the real chain at the latest block and the result is recorded. P&L is what it would have made if it had landed first."),
      h("p", { class: "small" }, h("b", { style: "color:#fff" }, "P&L: "), "profit after gas. Only one trade per block can land, so we count the best one in each block."),
      h("p", { class: "small" }, h("b", { style: "color:#fff" }, "Gas: "), "the network fee paid to include the transaction. About half a cent on Base."),
      h("p", { class: "small" }, h("b", { style: "color:#fff" }, "Attempts / wins / reverts: "), "trades tested / profitable ones / ones that cancelled themselves because the gap closed."),
      h("p", { class: "small" }, h("b", { style: "color:#fff" }, "Loss limit: "), "each strategy pauses itself when it has lost $3 in a day (gas on failed trades counts) and resumes at midnight Athens time. Each strategy has its own limit. Everything also stops if the wallet falls below 0.045 ETH."),
      h("p", { class: "small" }, h("b", { style: "color:#fff" }, "Read-only: "), "this app cannot send money or sign anything.")),
    h("h2", {}, "Add to home screen"),
    h("div", { class: "card" }, h("p", { class: "small" }, h("b", { style: "color:#fff" }, "iPhone (Safari): "), "tap the Share button, then 'Add to Home Screen'."), h("p", { class: "small" }, h("b", { style: "color:#fff" }, "Android (Chrome): "), "tap the ⋮ menu, then 'Install app' or 'Add to Home screen'.")));
}

function render() {
  const v = $("#view"); if (!cache.state) { v.replaceChildren(h("div", { class: "empty" }, "Loading…")); return; }
  const st = cache.state; $("#banner").textContent = st.live ? "LIVE · real money" : "Practice mode · no real money";
  v.replaceChildren(tab === "home" ? homeView(st) : tab === "trades" ? tradesView() : tab === "feed" ? feedView() : howView());
}
async function get(u) { const r = await fetch(u, { credentials: "same-origin", cache: "no-store" }); if (r.status === 401) { location.href = "/login"; throw 0; } return r.json(); }
let busy = false;
async function load() {
  if (busy) return; busy = true;
  try {
    cache.state = await get("/api/state"); cache.at = Date.now();
    cache.feed = (await get("/api/feed?limit=60")).events;
    cache.trades = cache.trades || {}; cache.trades[strat] = (await get("/api/trades?strategy=" + strat + "&limit=100")).trades;
    $("#dot").className = "dot on"; $("#upd").textContent = "LIVE";
  } catch (e) { if (e !== 0) { $("#dot").className = "dot off"; $("#upd").textContent = "OFFLINE"; } }
  busy = false; render();
}
nav(); render(); load();
setInterval(() => { if (!document.hidden) load(); }, 5000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
