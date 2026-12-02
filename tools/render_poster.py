"""把 docs/使用说明 下的 HTML 渲染成 2 倍清晰度的 PNG（高度按内容自动量）。

用法：.venv/bin/python tools/render_poster.py 使用说明
      .venv/bin/python tools/render_poster.py 产品介绍      （不带参数：两个都出）
"""
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.browser_live_test import WS  # noqa: E402

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
DIR = ROOT / "docs" / "使用说明"
PORT = 9479


def render(name: str) -> Path:
    src = DIR / f"{name}.html"
    out = DIR / f"{name}.png"
    chrome = subprocess.Popen([
        CHROME, "--headless=new", "--no-sandbox", "--disable-gpu", "--in-process-gpu", "--no-first-run",
        f"--remote-debugging-port={PORT}", "--remote-allow-origins=*", "--window-size=1600,2000", src.as_uri()],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        targets, height = None, 3000
        for _ in range(80):
            try:
                targets = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json", timeout=2).read())
                if any(t.get("type") == "page" for t in targets): break
            except OSError: pass
            time.sleep(0.3)
        ws = WS(next(t for t in targets if t.get("type") == "page")["webSocketDebuggerUrl"])
        for _ in range(40):
            time.sleep(0.25)
            r = ws.call(1, "Runtime.evaluate", {"expression": "document.fonts.status === 'loaded' && [...document.images].every(i => i.complete && i.naturalWidth > 0) ? document.documentElement.scrollHeight : 0", "returnByValue": True})
            height = r.get("result", {}).get("value") or 0
            if height: break
        ws.sock.close()
    finally:
        chrome.terminate()
    subprocess.run([CHROME, "--headless=new", "--no-sandbox", "--disable-gpu", "--in-process-gpu", "--hide-scrollbars",
                    "--force-device-scale-factor=2", f"--window-size=1600,{height}", f"--screenshot={out}", src.as_uri()],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    print(f"{out.name}：1600 x {height}（2 倍图 {out.stat().st_size // 1024} KB）")
    return out


if __name__ == "__main__":
    for n in (sys.argv[1:] or ["使用说明", "产品介绍"]):
        render(n)
