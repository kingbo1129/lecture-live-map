"""在线版验证：真实浏览器打开 GitHub Pages 上的网页（没有本地助手），检查页面、课程包、设置、各档大脑。

用法：
    .venv/bin/python tools/online_check.py [web]     加上 web 时顺带试“浏览器自带模型”这一档（要从 huggingface.co 下载约 1 GB，要开 VPN）

课程包不公开，所以这里把本机的 data/cds701-lec3/course_package.json 先放进浏览器的 localStorage 再打开页面。
"""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.browser_live_test import WS  # noqa: E402

SITE = "https://kingbo1129.github.io/lecture-live-map/"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
DEBUG_PORT = 9477
PROFILE = Path("/tmp/lecture-audio/chrome-online")


def main() -> None:
    try_web = "web" in sys.argv[1:]
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or os.environ.get("HTTP_PROXY") or ""
    proxy_args = [f"--proxy-server={proxy}", "--proxy-bypass-list=<-loopback>"] if proxy else []
    pkg = json.loads((ROOT / "data" / "cds701-lec3" / "course_package.json").read_text(encoding="utf-8"))
    chrome = subprocess.Popen([
        CHROME, "--headless=new", "--no-sandbox", "--enable-unsafe-webgpu", "--use-angle=metal",
        "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required",
        "--no-first-run", "--no-default-browser-check", f"--remote-debugging-port={DEBUG_PORT}", "--remote-allow-origins=*",
        *proxy_args, f"--user-data-dir={PROFILE}", SITE], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    bad = []
    def check(name, ok, detail=""):
        print(("通过  " if ok else "失败  ") + name + (f"  ({detail})" if detail else ""), flush=True)
        if not ok: bad.append(name)
    try:
        targets = None
        for _ in range(80):
            try:
                targets = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{DEBUG_PORT}/json", timeout=2).read())
                if any(t.get("type") == "page" for t in targets): break
            except OSError: pass
            time.sleep(0.3)
        page = next(t for t in targets if t.get("type") == "page")
        ws = WS(page["webSocketDebuggerUrl"])
        n = [100]

        def ev(expr, aw=False):
            n[0] += 1
            r = ws.call(n[0], "Runtime.evaluate", {"expression": expr, "awaitPromise": aw, "returnByValue": True})
            res = r.get("result", {})
            if "exceptionDetails" in r: return "异常：" + r["exceptionDetails"].get("exception", {}).get("description", "")[:300]
            return res.get("value")

        for _ in range(90):
            time.sleep(1)
            title = ev("document.title")
            if title: break
        check("页面能打开", title == "课堂实时导图", title)
        check("是网页版（没有本地助手）", ev("typeof window !== 'undefined' && document.getElementById('radio-web') !== null"))
        # 放入课程包
        count = lambda items: sum(1 + count(x.get("children", [])) for x in items)
        ev("localStorage.setItem('lecture-web-courses', " + json.dumps(json.dumps({pkg["id"]: {**pkg, "nodes_count": count(pkg["outline"])}}, ensure_ascii=False)) + "); 1")
        ws.call(1, "Page.navigate", {"url": SITE + "?course=cds701-lec3&selftest=web"})
        for _ in range(60):
            time.sleep(0.5)
            if ev("typeof window.__lecture") == "object": break
        check("课程包装入（46 个节点）", ev("window.__lecture && window.__lecture.state.nodes.size") == 46)
        check("脚本与样式都在（相对路径）", ev("getComputedStyle(document.body).fontFamily.includes('system') || getComputedStyle(document.body).fontFamily.includes('PingFang')") is True,
              ev("getComputedStyle(document.body).fontFamily.slice(0, 40)"))
        for _ in range(20):
            time.sleep(0.5)
            chips = ev("[...document.querySelectorAll('.schip span')].map((s) => s.textContent).join(' | ')")
            if chips and "检查中" not in chips: break
        check("课前检查显示浏览器版说明", "浏览器版" in chips, chips)
        check("麦克风区提示开 VPN", "VPN" in (ev("document.getElementById('sec-mic').innerText") or ""))
        # 本地 Ollama 从在线地址访问：需要 OLLAMA_ORIGINS
        ev("document.querySelector('input[name=brain][value=ollama]').checked = true; document.querySelector('input[name=brain][value=ollama]').dispatchEvent(new Event('change')); document.getElementById('brain-url').value = 'http://localhost:11436'; document.getElementById('setup-save').click(); 1")
        time.sleep(5)
        status = ev("document.getElementById('brain-status').textContent")
        print("   本地 Ollama 从在线地址检查：" + str(status)[:200])
        # 不用大脑：开始 → 结束
        ev("document.querySelector('input[name=brain][value=none]').checked = true; document.querySelector('input[name=brain][value=none]').dispatchEvent(new Event('change')); document.getElementById('setup-save').click(); 1")
        time.sleep(2)
        ws.call(2, "Runtime.evaluate", {"expression": "window.__lecture.startLive()", "awaitPromise": True})
        time.sleep(3)
        check("不用大脑也能开始上课", ev("document.getElementById('btn-live').textContent") == "上课中", ev("document.getElementById('live-status').textContent"))
        ws.call(3, "Runtime.evaluate", {"expression": "window.__lecture.stopLive()", "awaitPromise": True})
        time.sleep(1.5)
        check("结束上课有小结", ev("!document.getElementById('end-panel').hidden") is True)
        if try_web:
            ev("document.querySelector('input[name=brain][value=web]').checked = true; document.querySelector('input[name=brain][value=web]').dispatchEvent(new Event('change')); document.getElementById('setup-save').click(); 1")
            time.sleep(2)
            ws.call(4, "Runtime.evaluate", {"expression": "document.getElementById('brain-test').click()"})
            for _ in range(1200):
                time.sleep(2)
                out = ev("document.getElementById('brain-result').textContent")
                if out and not out.startswith("大脑正在装载") and not out.startswith("正在装载"): break
                if _ % 15 == 0: print("   " + str(out)[:160], flush=True)
            check("浏览器自带模型：下载并试一句", str(out).startswith("耗时"), out)
        ws.sock.close()
    finally:
        chrome.terminate()
        try: chrome.wait(timeout=5)
        except subprocess.TimeoutExpired: chrome.kill()
    print("\n在线版验证：" + ("全部通过" if not bad else f"{len(bad)} 项失败：" + "；".join(bad)))
    raise SystemExit(1 if bad else 0)


if __name__ == "__main__":
    main()
