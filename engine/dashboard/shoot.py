"""Mobile screenshots of every view via headless Chrome (dev tool; reads the session cookie from a curl jar, never prints it)."""
import asyncio, base64, json, subprocess, sys, time, urllib.request, websockets, os
OUT = os.environ.get("OUT", os.path.join(os.path.dirname(os.path.abspath(__file__)), "screenshots")); JAR = os.environ.get("JAR", "/tmp/kb.jar"); BASE = os.environ.get("BASE", "http://localhost:8000")
cookie = [l.split("\t")[-1].strip() for l in open(JAR) if "kb_session" in l][0]
ch = subprocess.Popen(["/usr/bin/google-chrome", "--headless=new", "--no-sandbox", "--disable-gpu", "--remote-debugging-port=9333", "--user-data-dir=/tmp/kb-chrome", "--window-size=390,844", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
async def main():
    for _ in range(40):
        try: ws_url = [t for t in json.load(urllib.request.urlopen("http://localhost:9333/json")) if t["type"] == "page"][0]["webSocketDebuggerUrl"]; break
        except Exception: time.sleep(.25)
    async with websockets.connect(ws_url, max_size=50_000_000) as ws:
        n = 0; errs = []
        async def cmd(m, **p):
            nonlocal n; n += 1; i = n; await ws.send(json.dumps({"id": i, "method": m, "params": p}))
            while True:
                r = json.loads(await ws.recv())
                if r.get("method") == "Runtime.exceptionThrown": errs.append(r["params"]["exceptionDetails"]["text"] + str(r["params"]["exceptionDetails"].get("exception", {}).get("description", "")))
                if r.get("method") == "Runtime.consoleAPICalled" and r["params"]["type"] == "error": errs.append(str(r["params"]["args"]))
                if r.get("id") == i: return r.get("result", {})
        async def shot(name, full=True):
            if full:
                h = (await cmd("Runtime.evaluate", expression="Math.max(document.documentElement.scrollHeight,844)", returnByValue=True))["result"]["value"]
                await cmd("Emulation.setDeviceMetricsOverride", width=390, height=min(h, 4000), deviceScaleFactor=2, mobile=True)
            d = (await cmd("Page.captureScreenshot", format="png"))["data"]; open(f"{OUT}/{name}.png", "wb").write(base64.b64decode(d)); print("saved", name)
        await cmd("Runtime.enable"); await cmd("Page.enable"); await cmd("Network.enable")
        await cmd("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=2, mobile=True)
        await cmd("Emulation.setUserAgentOverride", userAgent="Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")
        await cmd("Page.navigate", url=BASE + "/login"); await asyncio.sleep(1.5); await shot("0-login", False)
        await cmd("Network.setCookie", name="kb_session", value=cookie, url=BASE)
        await cmd("Page.navigate", url=BASE + "/"); await asyncio.sleep(3)
        for i, name in enumerate(["1-home", "2-trades", "3-feed", "4-how"]):
            await cmd("Runtime.evaluate", expression=f"document.querySelectorAll('#nav button')[{i}].click()"); await asyncio.sleep(1.5)
            await cmd("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=2, mobile=True)
            await shot(name)
        await cmd("Runtime.evaluate", expression="document.querySelectorAll('#nav button')[1].click();document.querySelectorAll('.seg button')[1].click()"); await asyncio.sleep(2); await shot("2b-trades-liquidations")
        print("JS errors:", errs or "none")
asyncio.run(main()); ch.terminate()
