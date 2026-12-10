"""Collateral -> loan-token sell routes, built from the engine's pool universe (same Hop format as FlashArbV2).
A route is only accepted if every pool on it is deep enough for the size we would sell ("skip what we can't sell")."""
import json, os, time
from eth_abi import encode, decode
from eth_utils import to_checksum_address
from rpc import sel
H = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.join(H, "..", "..", "..")
ZERO = "0x0000000000000000000000000000000000000000"
WETH = "0x4200000000000000000000000000000000000006"; USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
CBBTC = "0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf"
HUBS = [WETH, USDC, CBBTC]

class Routes:
    def __init__(self, rpc, prices, log):
        self.rpc, self.prices, self.log = rpc, prices, log
        U = json.load(open(os.path.join(ROOT, "data2/universe.json")))
        self.tok = {k.lower(): tuple(v) for k, v in U["tokens"].items()}
        for k, v in json.load(open(os.path.join(H, "meta_base.json")))["tokens"].items(): self.tok.setdefault(k.lower(), (v["symbol"], v["decimals"]))
        self.pools = [p for p in U["pools"] if p["kind"] in (0, 1, 2)]
        self.depth = {}; self.t = 0; self.cache = {}

    def refresh_depth(self):
        calls = []
        for p in self.pools:
            for t in (p["t0"], p["t1"]):
                calls.append((t, sel("balanceOf(address)") + encode(["address"], [to_checksum_address(p["pool"])])))
        res = self.rpc.multicall(calls)
        for i, p in enumerate(self.pools):
            usd = []
            for j, t in enumerate((p["t0"], p["t1"])):
                ok, rd = res[2 * i + j]
                bal = decode(["uint256"], rd)[0] if ok and len(rd) >= 32 else 0
                px = self.prices.get(t.lower()); d = self.dec(t)
                usd.append(bal / 10 ** d * px if px else 0)
            self.depth[p["pool"].lower()] = min(usd)          # USD on the thinner side
        self.t = time.time(); self.cache = {}
        self.log(f"routes: depth refreshed for {len(self.pools)} pools")

    def ensure_tokens(self, toks):
        """Read symbol/decimals on-chain for tokens not in the pool universe (needed for correct USD math)."""
        need = [t.lower() for t in set(toks) if t and t.lower() not in self.tok]
        if not need: return
        res = self.rpc.multicall([c for t in need for c in ((t, sel("decimals()")), (t, sel("symbol()")))])
        for i, t in enumerate(need):
            d = decode(["uint8"], res[2 * i][1])[0] if res[2 * i][0] and len(res[2 * i][1]) >= 32 else 18
            try: sym = decode(["string"], res[2 * i + 1][1])[0][:12]
            except Exception: sym = t[:8]
            self.tok[t] = (sym, d)

    def sym(self, t): return self.tok.get(t.lower(), (t[:8], 18))[0]

    FACT = [("UniV3", "0x33128a8fC17869897dcE68Ed026d694621f6FDfD", "getPool(address,address,uint24)", "uint24", [100, 500, 3000, 10000], 1),
            ("PancakeV3", "0x0BFbCF9fa4f9C56B0F40a671Ad40E0805A091865", "getPool(address,address,uint24)", "uint24", [100, 500, 2500, 10000], 1),
            ("AeroCL", "0x5e7BB104d84c7CB9B682AaC2F3d509f5F406809A", "getPool(address,address,int24)", "int24", [1, 50, 100, 200, 2000], 1),
            ("AeroCL2", "0xaDe65c38CD4849aDBA595a4323a8C7DdfE89716a", "getPool(address,address,int24)", "int24", [1, 50, 100, 200, 2000], 1),
            ("Aerodrome", "0x420DD381b31aEf6683db6B902084cB0FFECe40Da", "getPool(address,address,bool)", "bool", [True, False], 2)]

    def discover(self, tokens, partners):
        """Find pools for every (collateral, partner) pair straight from the DEX factories, so routes are not
        limited to the arb universe. Uniswap V4 pools are not used for liquidation routes (yet)."""
        have = {p["pool"].lower() for p in self.pools}
        pairs = sorted({tuple(sorted((a.lower(), b.lower()))) for a in tokens for b in partners if a and b and a.lower() != b.lower()})
        calls, meta = [], []
        for a, b in pairs:
            for name, f, sig, typ, args, kind in self.FACT:
                for x in args:
                    calls.append((f, sel(sig) + encode(["address", "address", typ], [to_checksum_address(a), to_checksum_address(b), x])))
                    meta.append((a, b, name, x, kind))
        res = self.rpc.multicall(calls, chunk=300); n = 0
        for (a, b, name, x, kind), (okk, rd) in zip(meta, res):
            if not okk or len(rd) < 32: continue
            pool = "0x" + rd[12:32].hex()
            if int(pool, 16) == 0 or pool in have: continue
            have.add(pool); n += 1
            self.pools.append(dict(kind=kind, pool=to_checksum_address(pool), t0=to_checksum_address(a), t1=to_checksum_address(b), fee=0, label=f"{name}-{x}"))
        self.log(f"routes: discovered {n} extra pools from DEX factories for {len(pairs)} token pairs")

    def dec(self, t):
        return self.tok.get(t.lower(), ("", 18))[1]

    def _edges(self, a, b):
        a, b = a.lower(), b.lower(); out = []
        for p in self.pools:
            t0, t1 = p["t0"].lower(), p["t1"].lower()
            if {t0, t1} == {a, b}:
                out.append((self.depth.get(p["pool"].lower(), 0), p))
        return sorted(out, key=lambda x: -x[0])

    @staticmethod
    def hop(p, tin, tout):
        fee = p["fee"] if p["kind"] == 0 else 0
        return (p["kind"], to_checksum_address(p["pool"]), to_checksum_address(tin), to_checksum_address(tout), fee, 0, ZERO)

    def best(self, coll, debt, size_usd):
        """Return (hops, min_depth_usd, label) or (None, reason)."""
        coll, debt = coll.lower(), debt.lower()
        if coll == debt: return [], float("inf"), "same-token"
        if time.time() - self.t > 1800: self.refresh_depth()
        key = (coll, debt)
        if key not in self.cache:
            cands = []
            for d, p in self._edges(coll, debt)[:2]:
                cands.append((d, [self.hop(p, coll, debt)], p["label"]))
            for hub in HUBS:
                if hub in (coll, debt): continue
                e1, e2 = self._edges(coll, hub), self._edges(hub, debt)
                if e1 and e2:
                    (d1, p1), (d2, p2) = e1[0], e2[0]
                    cands.append((min(d1, d2), [self.hop(p1, coll, hub), self.hop(p2, hub, debt)], p1["label"] + ">" + p2["label"]))
            cands.sort(key=lambda x: -x[0])
            self.cache[key] = cands
        cands = self.cache[key]
        if not cands: return None, 0, f"no-route({self.sym(coll)}>{self.sym(debt)})"
        d, hops, label = cands[0]
        if d < 3 * size_usd: return None, d, f"thin-route({self.sym(coll)}>{self.sym(debt)} depth ${d:,.0f} < 3x ${size_usd:,.0f})"
        return hops, d, label
