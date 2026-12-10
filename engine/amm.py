"""Off-chain AMM math, integer-exact ports of the on-chain code (no RPC in the hot path).
V2 (constant product), Aerodrome/Solidly v2 (volatile + stable), V3/V4 concentrated liquidity
with tick crossing over the ticks we have loaded locally."""
import bisect
Q96 = 1 << 96
MIN_TICK, MAX_TICK = -887272, 887272

def mul_div(a, b, c): return a * b // c
def mul_div_up(a, b, c):
    q, r = divmod(a * b, c); return q + (1 if r else 0)
def div_up(a, b):
    q, r = divmod(a, b); return q + (1 if r else 0)

_TM = [0xfffcb933bd6fad37aa2d162d1a594001, 0xfff97272373d413259a46990580e213a, 0xfff2e50f5f656932ef12357cf3c7fdcc,
       0xffe5caca7e10e4e61c3624eaa0941cd0, 0xffcb9843d60f6159c9db58835c926644, 0xff973b41fa98c081472e6896dfb254c0,
       0xff2ea16466c96a3843ec78b326b52861, 0xfe5dee046a99a2a811c461f1969c3053, 0xfcbe86c7900a88aedcffc83b479aa3a4,
       0xf987a7253ac413176f2b074cf7815e54, 0xf3392b0822b70005940c7a398e4b70f3, 0xe7159475a2c29b7443b29c7fa6e889d9,
       0xd097f3bdfd2022b8845ad8f792aa5825, 0xa9f746462d870fdf8a65dc1f90e061e5, 0x70d869a156d2a1b890bb3df62baf32f7,
       0x31be135f97d08fd981231505542fcfa6, 0x9aa508b5b7a84e1c677de54f3e99bc9, 0x5d6af8dedb81196699c329225ee604,
       0x2216e584f5fa1ea926041bedfe98, 0x48a170391f7dc42444e8fa2]
_SQ = {}
def sqrt_at_tick(tick):
    v = _SQ.get(tick)
    if v is not None: return v
    a = abs(tick)
    r = _TM[0] if a & 1 else 1 << 128
    for i in range(1, 20):
        if a & (1 << i): r = (r * _TM[i]) >> 128
    if tick > 0: r = ((1 << 256) - 1) // r
    v = (r >> 32) + (1 if r % (1 << 32) else 0)
    _SQ[tick] = v; return v

def amt0_delta(sa, sb, L, up):
    if sa > sb: sa, sb = sb, sa
    n1, n2 = L << 96, sb - sa
    return div_up(mul_div_up(n1, n2, sb), sa) if up else mul_div(n1, n2, sb) // sa
def amt1_delta(sa, sb, L, up):
    if sa > sb: sa, sb = sb, sa
    return mul_div_up(L, sb - sa, Q96) if up else mul_div(L, sb - sa, Q96)
def next_sqrt_in(sp, L, amt, zf):
    if zf:
        n1 = L << 96
        return mul_div_up(n1, sp, n1 + amt * sp)
    return sp + (amt << 96) // L

def swap_step(sp, target, L, rem, fee):
    zf = sp >= target
    less = mul_div(rem, 10**6 - fee, 10**6)
    ain = amt0_delta(target, sp, L, True) if zf else amt1_delta(sp, target, L, True)
    nxt = target if less >= ain else next_sqrt_in(sp, L, less, zf)
    mx = nxt == target
    if zf:
        ain = ain if mx else amt0_delta(nxt, sp, L, True); aout = amt1_delta(nxt, sp, L, False)
    else:
        ain = ain if mx else amt1_delta(sp, nxt, L, True); aout = amt0_delta(sp, nxt, L, False)
    feeamt = rem - ain if not mx else mul_div_up(ain, fee, 10**6 - fee)
    return nxt, ain, aout, feeamt

class CL:
    """Concentrated-liquidity pool state (Uni V3, Pancake V3, Aerodrome Slipstream, Uni V4)."""
    __slots__ = ("sqrt", "tick", "L", "fee", "ts", "ticks", "net", "lo", "hi", "ok")
    def __init__(self): self.sqrt = 0; self.tick = 0; self.L = 0; self.fee = 0; self.ts = 1; self.ticks = []; self.net = {}; self.lo = 0; self.hi = 0; self.ok = False
    def set_ticks(self, net, lo, hi):
        self.net = net; self.ticks = sorted(net); self.lo = lo; self.hi = hi
    def mid_rate(self, zf):
        p = (self.sqrt / Q96) ** 2
        f = 1 - self.fee / 1e6
        return p * f if zf else (f / p if p else 0.0)
    def out(self, zf, amt, max_steps=40):
        if not self.ok or self.L == 0 and not self.ticks: return 0
        sp, tick, L, rem, out = self.sqrt, self.tick, self.L, amt, 0
        ticks = self.ticks
        for _ in range(max_steps):
            if rem <= 0: return out
            if zf:
                i = bisect.bisect_right(ticks, tick) - 1
                nt = ticks[i] if i >= 0 else None
                edge = nt if nt is not None and nt >= self.lo else self.lo
            else:
                i = bisect.bisect_right(ticks, tick)
                nt = ticks[i] if i < len(ticks) else None
                edge = nt if nt is not None and nt <= self.hi else self.hi
            edge = max(MIN_TICK, min(MAX_TICK, edge))
            target = sqrt_at_tick(edge)
            if (zf and target >= sp) or (not zf and target <= sp):   # already at/beyond edge
                if nt is None or edge != nt: return 0
            if L == 0:
                sp2 = target; ain = aout = fa = 0
            else:
                sp2, ain, aout, fa = swap_step(sp, target, L, rem, self.fee)
            rem -= ain + fa; out += aout; sp = sp2
            if sp == target:
                if nt is None or edge != nt: return 0 if rem > 0 else out    # ran past the ticks we loaded: unknown
                dn = self.net.get(nt, 0)
                L = L - dn if zf else L + dn
                if L < 0: return 0
                tick = nt - 1 if zf else nt
        return 0 if rem > 0 else out

class CPMM:
    """Uniswap-V2-style pair. fee in millionths."""
    __slots__ = ("r0", "r1", "fee", "ok")
    def __init__(self, fee): self.r0 = 0; self.r1 = 0; self.fee = fee; self.ok = False
    def mid_rate(self, zf):
        if not self.r0 or not self.r1: return 0.0
        f = 1 - self.fee / 1e6
        return self.r1 / self.r0 * f if zf else self.r0 / self.r1 * f
    def out(self, zf, amt):
        rin, rout = (self.r0, self.r1) if zf else (self.r1, self.r0)
        if not rin or not rout: return 0
        a = amt * (10**6 - self.fee)
        return a * rout // (rin * 10**6 + a)

class Solidly:
    """Aerodrome v2 pool (volatile x*y=k or stable x^3y+y^3x). fee in bps of 10000."""
    __slots__ = ("r0", "r1", "fee", "stable", "d0", "d1", "ok")
    def __init__(self): self.r0 = self.r1 = 0; self.fee = 30; self.stable = False; self.d0 = self.d1 = 10**18; self.ok = False
    def _k(self, x, y):
        if self.stable:
            _x = x * 10**18 // self.d0; _y = y * 10**18 // self.d1
            a = _x * _y // 10**18; b = _x * _x // 10**18 + _y * _y // 10**18
            return a * b // 10**18
        return x * y
    @staticmethod
    def _f(x0, y): return x0 * (y * y // 10**18 * y // 10**18) // 10**18 + (x0 * x0 // 10**18 * x0 // 10**18) * y // 10**18
    @staticmethod
    def _d(x0, y): return 3 * x0 * (y * y // 10**18) // 10**18 + (x0 * x0 // 10**18 * x0 // 10**18)
    def _get_y(self, x0, xy, y):
        for _ in range(255):
            k = self._f(x0, y)
            if k < xy:
                dy = (xy - k) * 10**18 // self._d(x0, y)
                if dy == 0:
                    if k == xy or self._k(x0, y + 1) > xy: return y + 1 if k != xy else y
                    dy = 1
                y += dy
            else:
                dy = (k - xy) * 10**18 // self._d(x0, y)
                if dy == 0:
                    if k == xy or self._f(x0, y - 1) < xy: return y
                    dy = 1
                y -= dy
        return y
    def mid_rate(self, zf):
        if not self.r0 or not self.r1: return 0.0
        probe = max(1, (self.r0 if zf else self.r1) // 10**6)
        return self.out(zf, probe) / probe
    def out(self, zf, amt):
        if not self.r0 or not self.r1: return 0
        amt -= amt * self.fee // 10000
        if not self.stable:
            rin, rout = (self.r0, self.r1) if zf else (self.r1, self.r0)
            return amt * rout // (rin + amt)
        xy = self._k(self.r0, self.r1)
        r0 = self.r0 * 10**18 // self.d0; r1 = self.r1 * 10**18 // self.d1
        ra, rb = (r0, r1) if zf else (r1, r0)
        a = amt * 10**18 // (self.d0 if zf else self.d1)
        y = rb - self._get_y(a + ra, xy, rb)
        return max(0, y * (self.d1 if zf else self.d0) // 10**18)
