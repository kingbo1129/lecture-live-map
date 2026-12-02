"""真麦克风验证网页版的识别链路：浏览器自带语音识别 → 切句 → 纠正术语 → 攒批（tools/mic_lab_test.py）。

用法（先启动本地助手，它会提供页面和课程包）：
    .venv/bin/python run.py 8765 --no-open
    .venv/bin/python tools/mic_lab_test.py [秒数，默认 40] [课程 id，默认 cds701-lec3]

会弹出一个 Chrome 窗口并自动开始听，需要有人对着麦克风念一段课堂内容。
Chrome 用环境变量里的代理（Chrome 不认 HTTP_PROXY，这里显式传给它）。
假麦克风配合 Chrome 自带识别不可靠（2026-12-02 实测：空结果或乱码），所以这一项只能真人试。
"""
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.browser_live_test import WS  # noqa: E402

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
BASE = "http://localhost:8765"
DEBUG_PORT = 9455
PROFILE = Path("/tmp/lecture-audio/chrome-mic-lab")


def main() -> None:
    seconds = int(sys.argv[1]) if len(sys.argv) > 1 else 40
    course = sys.argv[2] if len(sys.argv) > 2 else "cds701-lec3"
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or os.environ.get("HTTP_PROXY") or ""
    proxy_args = [f"--proxy-server={proxy}", "--proxy-bypass-list=<-loopback>"] if proxy else []  # 本机页面不走代理
    print(f"代理：{proxy or '（无，直连）'}")
    chrome = subprocess.Popen([
        CHROME, "--no-sandbox", "--no-first-run", "--no-default-browser-check", "--window-size=1000,900",
        "--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required",
        f"--remote-debugging-port={DEBUG_PORT}", "--remote-allow-origins=*", *proxy_args,
        f"--user-data-dir={PROFILE}", f"{BASE}/mic-lab.html?course={course}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        targets = None
        for _ in range(60):
            try:
                targets = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{DEBUG_PORT}/json", timeout=2).read())
                if any(t.get("type") == "page" for t in targets):
                    break
            except OSError:
                pass
            time.sleep(0.3)
        page = next(t for t in targets if t.get("type") == "page")
        ws = WS(page["webSocketDebuggerUrl"])
        # 等页面把课程包取到，再自动按“开始”
        for _ in range(50):
            ready = ws.call(11, "Runtime.evaluate", {"expression": "document.getElementById('btn').value !== undefined && window.__micReady", "returnByValue": True})
            if ready.get("result", {}).get("value"):
                break
            time.sleep(0.3)
        time.sleep(1.5)
        print("开始听了，请现在对着麦克风念一段（约 %d 秒）…" % seconds)
        ws.call(12, "Runtime.evaluate", {"expression": "document.getElementById('btn').click()", "awaitPromise": True})
        t0 = time.time()
        while time.time() - t0 < seconds:
            time.sleep(5)
            got = ws.call(int(time.time() * 10) % 100000, "Runtime.evaluate", {"expression": "JSON.stringify({state: document.getElementById('state').textContent, partial: document.getElementById('partial').textContent, running: window.__mic && window.__mic.speech.running, restarts: window.__mic && window.__mic.speech.restarts})", "returnByValue": True})
            print(f"[{time.time() - t0:4.0f}s] {got.get('result', {}).get('value', '')[:160]}")
        got = ws.call(13, "Runtime.evaluate", {"expression": "JSON.stringify({log: document.getElementById('log').textContent, sentences: window.__mic.org.events.filter((e) => e.type === 'sentence').length, stats: window.__mic.org.snapshot(), batch: window.__mic.org.pending.map((s) => s.text)})", "returnByValue": True})
        data = json.loads(got.get("result", {}).get("value", "{}"))
        ws.sock.close()
    finally:
        chrome.terminate()
        try:
            chrome.wait(timeout=5)
        except subprocess.TimeoutExpired:
            chrome.kill()
    print("\n页面记录：\n" + data.get("log", ""))
    stats = data.get("stats", {})
    print(f"\n句子 {stats.get('sentences')} 条，识别器最终结果 {stats.get('utterances')} 个，录了 {stats.get('audio_seconds')} 秒")
    if data.get("batch"):
        print("还没攒够一批的字：" + " | ".join(data["batch"]))


if __name__ == "__main__":
    main()
