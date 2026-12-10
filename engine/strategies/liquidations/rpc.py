import requests, time, threading, itertools, random
from eth_abi import encode, decode
from eth_utils import keccak, to_checksum_address
MC3 = "0xcA11bde05977b3631167028862bE2a173976CA11"
def sel(sig): return keccak(text=sig)[:4]
def topic(sig): return "0x" + keccak(text=sig).hex()

class Rpc:
    """Throttled read-only JSON-RPC client (no signing / sending methods allowed)."""
    FORBIDDEN = ("eth_sendRawTransaction", "eth_sendTransaction", "eth_sign", "personal_sign", "eth_signTransaction")
    def __init__(self, urls, min_interval=0.12):
        self.urls = urls; self.min = min_interval; self.last = 0; self.lock = threading.Lock()
        self.s = requests.Session(); self.rr = itertools.count(); self.calls = 0; self.errors = 0
    def call(self, method, params, tries=5):
        assert method not in self.FORBIDDEN, "read-only client"
        err = None
        for i in range(tries):
            u = self.urls[(next(self.rr)) % len(self.urls)]
            with self.lock:
                dt = time.time() - self.last
                if dt < self.min: time.sleep(self.min - dt)
                self.last = time.time()
            try:
                self.calls += 1
                j = self.s.post(u, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=30).json()
                if "error" in j:
                    msg = str(j["error"])
                    if "revert" in msg.lower() or "execution" in msg.lower(): raise ValueError(msg)
                    raise RuntimeError(msg)
                return j["result"]
            except ValueError: raise
            except Exception as e:
                err = e; self.errors += 1; time.sleep(0.4 + random.random() * (1 + i))
        raise RuntimeError(str(err)[:300])
    def eth_call(self, to, data, block="latest", overrides=None, frm=None, gas=None):
        tx = {"to": to, "data": data if isinstance(data, str) else "0x" + data.hex()}
        if frm: tx["from"] = frm
        if gas: tx["gas"] = hex(gas)
        p = [tx, block] + ([overrides] if overrides else [])
        return bytes.fromhex(self.call("eth_call", p)[2:])
    def multicall(self, calls, block="latest", chunk=100):
        out = []
        for k in range(0, len(calls), chunk):
            part = calls[k:k + chunk]
            data = sel("aggregate3((address,bool,bytes)[])") + encode(["(address,bool,bytes)[]"], [[(to_checksum_address(t), True, cd) for t, cd in part]])
            out += decode(["(bool,bytes)[]"], self.eth_call(MC3, data, block))[0]
        return out
    def block(self): return int(self.call("eth_blockNumber", []), 16)
    def logs(self, frm, to, address, topics):
        return self.call("eth_getLogs", [{"fromBlock": hex(frm), "toBlock": hex(to), "address": address, "topics": topics}])
