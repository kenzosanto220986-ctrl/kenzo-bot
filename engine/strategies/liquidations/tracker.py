"""Borrower tracker for Morpho Blue (listed markets), Aave V3 and Moonwell on Base.
Health is computed from on-chain oracle prices; positions come from the event-built borrower set."""
import json, os, time, requests
from eth_abi import encode, decode
from eth_utils import to_checksum_address as cs
import liq_config as C
from rpc import sel
H = os.path.dirname(os.path.abspath(__file__))
META = json.load(open(os.path.join(H, "meta_base.json")))
WAD = 10 ** 18
def u(rd, types): return decode(types, rd)
def ok_dec(r, types):
    okk, rd = r
    if not okk or len(rd) < 32 * len(types): return None
    try: return decode(types, rd)
    except Exception: return None

class Prices(dict):
    """token(lower) -> USD. Seeded from saved prices, refreshed from the Aave and Moonwell oracles."""
    def __init__(self):
        super().__init__()
        for t, v in META["prices"].items(): self[t.lower()] = v["current"]
        self[C.USDC.lower()] = self.get(C.USDC.lower(), 1.0)

# =============================================================== Morpho Blue
class Morpho:
    name = "morpho"
    def __init__(self, rpc, prices, routes, log):
        self.rpc, self.prices, self.routes, self.log = rpc, prices, routes, log
        self.markets = {}      # id -> dict(params, lif, state, price, accounts)
        self.pos = {}          # (id, acct) -> (borrowShares, collateral)
        self.skipped = {}

    def load_markets(self, seen_ids):
        listed, cur = {}, None
        for _ in range(50):
            url = f"https://api.morpho.org/v0/blue/markets?chain_id=8453&listed=true&limit=100" + (f"&cursor={cur}" if cur else "")
            j = requests.get(url, timeout=30).json()
            for m in j["data"]:
                if m["chain_id"] == 8453: listed[m["market_id"].lower()] = m
            cur = j.get("cursor")
            if not cur or not j["data"]: break
        self.listed_count = len(listed)
        self.routes.ensure_tokens([m[k] for mid in seen_ids if (m := listed.get(mid.lower())) for k in ("loan_token", "collateral_token")])
        for mid in seen_ids:
            m = listed.get(mid.lower())
            if not m: self.skipped[mid] = "unlisted"; continue
            loan, coll = m["loan_token"].lower(), m["collateral_token"].lower()
            if loan not in self.prices: self.skipped[mid] = "loan-token-unpriced"; continue
            lltv = int(m["lltv_wad"])
            lif = min(115 * WAD // 100, WAD * WAD // (WAD - 3 * (WAD - lltv) // 10))
            self.markets[mid.lower()] = dict(id=mid.lower(), loan=loan, coll=coll, oracle=m["oracle_address"], irm=m["irm_address"], lltv=lltv, lif=lif,
                                             params=(cs(loan), cs(coll), cs(m["oracle_address"]), cs(m["irm_address"]), lltv), accounts=set(), state=None, price=None)
        self.log(f"morpho: {len(listed)} listed markets on Base; {len(self.markets)} of {len(seen_ids)} markets with on-chain activity kept ({len(self.skipped)} skipped as unlisted/unpriced)")

    def add_accounts(self, st_morpho):
        for mid, accts in st_morpho.items():
            m = self.markets.get(mid.lower())
            if m: m["accounts"].update(a.lower() for a in accts)

    def refresh_positions(self, keys=None):
        if keys is None: keys = [(mid, a) for mid, m in self.markets.items() for a in m["accounts"]]
        calls = [(C.MORPHO, sel("position(bytes32,address)") + encode(["bytes32", "address"], [bytes.fromhex(mid[2:]), cs(a)])) for mid, a in keys]
        res = self.rpc.multicall(calls, chunk=200)
        for (mid, a), r in zip(keys, res):
            d = ok_dec(r, ["uint256", "uint128", "uint128"])
            if d and d[1] > 0: self.pos[(mid, a)] = (d[1], d[2])
            else: self.pos.pop((mid, a), None)

    def refresh_markets(self):
        ids = [mid for mid in self.markets if any(k[0] == mid for k in self.pos)] if self.pos else list(self.markets)
        calls = []
        for mid in ids:
            m = self.markets[mid]
            calls.append((C.MORPHO, sel("market(bytes32)") + bytes.fromhex(mid[2:])))
            calls.append((m["params"][2], sel("price()")))
        res = self.rpc.multicall(calls)
        for i, mid in enumerate(ids):
            s = ok_dec(res[2 * i], ["uint128"] * 6); p = ok_dec(res[2 * i + 1], ["uint256"])
            m = self.markets[mid]
            if s: m["state"] = s
            m["price"] = p[0] if p else None
            if p and m["loan"] in self.prices:    # derive collateral USD from the market oracle
                ld, cd = self.routes.dec(m["loan"]), self.routes.dec(m["coll"])
                m["coll_usd"] = p[0] / 10 ** (36 + ld - cd) * self.prices[m["loan"]]

    def scan(self):
        """Yield candidate dicts for positions over (or near) their LLTV."""
        out = []
        for (mid, a), (bs, coll) in self.pos.items():
            m = self.markets[mid]; s = m["state"]; p = m["price"]
            if not s or not p or coll == 0: continue
            tba, tbs = s[2], s[3]
            borrowed = -(-bs * (tba + 1) // (tbs + 10 ** 6))
            maxb = coll * p // 10 ** 36 * m["lltv"] // WAD
            ratio = borrowed / maxb if maxb else 9.9
            ld = self.routes.dec(m["loan"]); debt_usd = borrowed / 10 ** ld * self.prices[m["loan"]]
            out.append(dict(proto="morpho", key=f"morpho:{mid[:10]}:{a}", acct=a, mid=mid, ratio=ratio, hf=1 / ratio if ratio else 99,
                            debt_usd=debt_usd, borrowed=borrowed, bs=bs, coll=coll, m=m))
        return out

    def plan(self, c):
        """Turn a liquidatable position into the exact liquidateMorpho args."""
        m = c["m"]; p = m["price"]; lif = m["lif"]
        coll_val = c["coll"] * p // 10 ** 36                   # in loan-token units
        repay_full_seize = coll_val * WAD // lif
        if repay_full_seize > c["borrowed"]:                   # collateral covers all debt -> repay all shares
            seized, repaid_sh = 0, c["bs"]; repaid = c["borrowed"]; seize_amt = c["borrowed"] * lif // WAD * 10 ** 36 // p
        else:                                                   # bad debt case: take all collateral
            seized, repaid_sh = c["coll"], 0; repaid = repay_full_seize; seize_amt = c["coll"]
        ld = self.routes.dec(m["loan"]); px = self.prices[m["loan"]]
        bonus_usd = (repaid * lif // WAD - repaid) / 10 ** ld * px
        size_usd = repaid / 10 ** ld * px * lif / WAD
        hops, depth, label = self.routes.best(m["coll"], m["loan"], size_usd)
        if hops is None: return None, label
        sig = "liquidateMorpho((address,address,address,address,uint256),address,uint256,uint256,(uint8,address,address,address,uint24,int24,address)[],uint256)"
        def calldata(min_profit):
            return sel(sig) + encode(["(address,address,address,address,uint256)", "address", "uint256", "uint256", "(uint8,address,address,address,uint24,int24,address)[]", "uint256"],
                                     [m["params"], cs(c["acct"]), seized, repaid_sh, hops, min_profit])
        return dict(calldata=calldata, profit_token=m["loan"], bonus_usd=bonus_usd, size_usd=size_usd, route=label,
                    debt_token=m["loan"], coll_token=m["coll"]), None

# =============================================================== Aave V3
class Aave:
    name = "aave"
    def __init__(self, rpc, prices, routes, log):
        self.rpc, self.prices, self.routes, self.log = rpc, prices, routes, log
        self.accounts = set(); self.data = {}; self.reserves = {}

    def load(self):
        r = self.rpc.multicall([(C.AAVE_POOL, sel("getReservesList()")), (C.AAVE_POOL, sel("ADDRESSES_PROVIDER()"))])
        lst = u(r[0][1], ["address[]"])[0]; prov = u(r[1][1], ["address"])[0]
        self.oracle = u(self.rpc.multicall([(prov, sel("getPriceOracle()"))])[0][1], ["address"])[0]
        res = self.rpc.multicall([(C.AAVE_POOL, sel("getReserveData(address)") + encode(["address"], [a])) for a in lst])
        for a, (okk, rd) in zip(lst, res):
            w = decode(["uint256"] * 15, rd[:480])
            cfg = w[0]
            self.reserves[a.lower()] = dict(asset=a.lower(), id=w[7], atoken="0x" + rd[8 * 32 + 12:9 * 32].hex(), vdebt="0x" + rd[10 * 32 + 12:11 * 32].hex(),
                                            lt=(cfg >> 16) & 0xffff, bonus=(cfg >> 32) & 0xffff, dec=(cfg >> 48) & 0xff)
        self.routes.ensure_tokens(list(self.reserves))
        self.refresh_prices()
        self.log(f"aave: {len(self.reserves)} reserves, oracle {self.oracle}")

    def refresh_prices(self):
        lst = list(self.reserves)
        res = self.rpc.multicall([(self.oracle, sel("getAssetPrice(address)") + encode(["address"], [cs(a)])) for a in lst])
        for a, r in zip(lst, res):
            d = ok_dec(r, ["uint256"])
            if d and d[0]: self.prices[a] = d[0] / 1e8

    def refresh(self, accts):
        accts = list(accts)
        res = self.rpc.multicall([(C.AAVE_POOL, sel("getUserAccountData(address)") + encode(["address"], [cs(a)])) for a in accts], chunk=120)
        for a, r in zip(accts, res):
            d = ok_dec(r, ["uint256"] * 6)
            if d and d[1] > 0: self.data[a] = d
            else: self.data.pop(a, None)

    def scan(self):
        out = []
        for a, d in self.data.items():
            hf = d[5] / WAD
            out.append(dict(proto="aave", key=f"aave:{a}", acct=a, hf=hf, ratio=1 / hf if hf else 9.9, debt_usd=d[1] / 1e8, coll_usd=d[0] / 1e8))
        return out

    def plan(self, c):
        a = c["acct"]; rs = list(self.reserves.values())
        calls = [(C.AAVE_POOL, sel("getUserConfiguration(address)") + encode(["address"], [cs(a)]))]
        for r in rs:
            calls.append((r["atoken"], sel("balanceOf(address)") + encode(["address"], [cs(a)])))
            calls.append((r["vdebt"], sel("balanceOf(address)") + encode(["address"], [cs(a)])))
        res = self.rpc.multicall(calls)
        ucfg = u(res[0][1], ["uint256"])[0]
        colls, debts = [], []
        for i, r in enumerate(rs):
            ab = u(res[1 + 2 * i][1], ["uint256"])[0]; db = u(res[2 + 2 * i][1], ["uint256"])[0]
            px = self.prices.get(r["asset"], 0)
            if ab and (ucfg >> (2 * r["id"] + 1)) & 1 and r["lt"] > 0: colls.append((ab / 10 ** r["dec"] * px, r, ab))
            if db: debts.append((db / 10 ** r["dec"] * px, r, db))
        if not colls or not debts: return None, "no-collateral-or-debt"
        colls.sort(key=lambda x: -x[0]); debts.sort(key=lambda x: -x[0])
        cusd, cr, _ = colls[0]; dusd, dr, dbal = debts[0]
        full = c["hf"] < 0.95 or c["debt_usd"] < 2000 or c["coll_usd"] < 2000
        cover_usd = min(dusd * (1 if full else 0.5), cusd / (cr["bonus"] / 1e4))
        bonus_usd = cover_usd * (cr["bonus"] / 1e4 - 1)
        amount = dbal + dbal // 1000                   # Aave caps debtToCover itself; flash surplus is repaid
        hops, depth, label = self.routes.best(cr["asset"], dr["asset"], cover_usd * cr["bonus"] / 1e4)
        if hops is None: return None, label
        lender = 0
        sig = "liquidateAave(uint8,address,address,address,uint256,(uint8,address,address,address,uint24,int24,address)[],uint256)"
        def calldata(min_profit, lender=lender):
            return sel(sig) + encode(["uint8", "address", "address", "address", "uint256", "(uint8,address,address,address,uint24,int24,address)[]", "uint256"],
                                     [lender, cs(cr["asset"]), cs(dr["asset"]), cs(a), amount, hops, min_profit])
        return dict(calldata=calldata, profit_token=dr["asset"], bonus_usd=bonus_usd, size_usd=cover_usd, route=label,
                    debt_token=dr["asset"], coll_token=cr["asset"], flash=(dr["asset"], amount)), None

# =============================================================== Moonwell
class Moonwell:
    name = "moonwell"
    def __init__(self, rpc, prices, routes, log):
        self.rpc, self.prices, self.routes, self.log = rpc, prices, routes, log
        self.accounts = set(); self.liq = {}; self.snap = {}
        self.mk = {m: v for m, v in META["mw"].items()}

    def load(self):
        cm = C.MOONWELL_COMPTROLLER
        r = self.rpc.multicall([(cm, sel("oracle()")), (cm, sel("closeFactorMantissa()")), (cm, sel("liquidationIncentiveMantissa()"))])
        self.routes.ensure_tokens([v["underlying"] for v in self.mk.values()])
        self.oracle = u(r[0][1], ["address"])[0]; self.cf = u(r[1][1], ["uint256"])[0]; self.inc = u(r[2][1], ["uint256"])[0]
        self.refresh_prices()
        self.log(f"moonwell: {len(self.mk)} markets, closeFactor {self.cf/1e18:.2f}, incentive {self.inc/1e18:.3f}")

    def refresh_prices(self):
        ms = list(self.mk)
        calls = []
        for m in ms:
            calls += [(self.oracle, sel("getUnderlyingPrice(address)") + encode(["address"], [cs(m)])), (m, sel("getCash()")), (m, sel("exchangeRateStored()"))]
        res = self.rpc.multicall(calls)
        for i, m in enumerate(ms):
            p = ok_dec(res[3 * i], ["uint256"]); cash = ok_dec(res[3 * i + 1], ["uint256"]); er = ok_dec(res[3 * i + 2], ["uint256"])
            und = self.mk[m]["underlying"]; d = self.routes.dec(und)
            if p and p[0]:
                self.mk[m]["price"] = p[0]; self.prices.setdefault(und, p[0] / 10 ** (36 - d))
            self.mk[m]["cash"] = cash[0] if cash else 0
            if er: self.mk[m]["er"] = er[0]

    def refresh(self, accts):
        accts = list(accts)
        res = self.rpc.multicall([(C.MOONWELL_COMPTROLLER, sel("getAccountLiquidity(address)") + encode(["address"], [cs(a)])) for a in accts], chunk=40)
        for a, r in zip(accts, res):
            d = ok_dec(r, ["uint256"] * 3)
            if d and d[0] == 0: self.liq[a] = (d[1] / 1e18, d[2] / 1e18)

    def refresh_snapshots(self, accts):
        accts = list(accts); ms = list(self.mk)
        calls = [(m, sel("getAccountSnapshot(address)") + encode(["address"], [cs(a)])) for a in accts for m in ms]
        res = self.rpc.multicall(calls, chunk=150)
        for i, a in enumerate(accts):
            s = {}
            for j, m in enumerate(ms):
                d = ok_dec(res[i * len(ms) + j], ["uint256"] * 4)
                if d and d[0] == 0 and (d[1] or d[2]): s[m] = d[1:]
            if any(v[1] for v in s.values()): self.snap[a] = s
            else: self.snap.pop(a, None); self.liq.pop(a, None)

    def borrow_usd(self, a):
        s = self.snap.get(a, {}); t = 0
        for m, (mb, bb, er) in s.items():
            p = self.mk[m].get("price", 0); t += bb * p / 1e36
        return t

    def scan(self):
        out = []
        for a, (liq, short) in self.liq.items():
            if a not in self.snap: continue
            b = self.borrow_usd(a)
            if b <= 0: continue
            hf = (b + liq - short) / b
            out.append(dict(proto="moonwell", key=f"moonwell:{a}", acct=a, hf=hf, ratio=1 / hf if hf > 0 else 9.9, debt_usd=b, short=short))
        return out

    def plan(self, c):
        a = c["acct"]; s = self.snap.get(a, {})
        debts = sorted([(bb * self.mk[m]["price"] / 1e36, m, bb) for m, (mb, bb, er) in s.items() if bb and self.mk[m].get("price")], reverse=True)
        colls = sorted([(mb * er / 1e18 * self.mk[m]["price"] / 1e36, m, mb, er) for m, (mb, bb, er) in s.items() if mb and self.mk[m].get("price")], reverse=True)
        if not debts or not colls: return None, "no-collateral-or-debt"
        dusd, md, bb = debts[0]; why = []
        for cusd, mc, mb, er in colls:
            pd, pc = self.mk[md]["price"], self.mk[mc]["price"]
            repay = bb * self.cf // WAD
            max_by_coll = mb * er // WAD * pc * WAD // (pd * self.inc)
            repay = min(repay, max_by_coll) * 995 // 1000
            if repay == 0: why.append(self.mk[mc]["symbol"] + ":repay-zero"); continue
            seize_und = repay * pd * self.inc // WAD // pc            # underlying of mc we receive (before protocol share)
            if seize_und > self.mk[mc].get("cash", 0):
                why.append(self.mk[mc]["symbol"] + ":no-cash-to-redeem"); continue
            und_d, und_c = self.mk[md]["underlying"], self.mk[mc]["underlying"]
            repay_usd = repay * pd / 1e36
            bonus_usd = repay_usd * (self.inc / 1e18 - 1) - repay_usd * self.inc / 1e18 * 0.03   # minus ~3% protocol seize share
            hops, depth, label = self.routes.best(und_c, und_d, repay_usd * self.inc / 1e18)
            if hops is None: why.append(label); continue
            sig = "liquidateMoonwell(uint8,address,address,address,uint256,(uint8,address,address,address,uint24,int24,address)[],uint256)"
            def calldata(min_profit, lender=0, md=md, mc=mc, repay=repay, hops=hops):
                return sel(sig) + encode(["uint8", "address", "address", "address", "uint256", "(uint8,address,address,address,uint24,int24,address)[]", "uint256"],
                                         [lender, cs(md), cs(mc), cs(a), repay, hops, min_profit])
            return dict(calldata=calldata, profit_token=und_d, bonus_usd=bonus_usd, size_usd=repay_usd, route=label,
                        debt_token=und_d, coll_token=und_c, flash=(und_d, repay)), None
        return None, "|".join(why)[:120] or "no-usable-collateral"
