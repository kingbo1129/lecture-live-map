"""网页版真人端到端：没有本地助手，页面只靠静态文件打开；真人对着麦克风念，浏览器识别 → 本地 Ollama 整理 → 页面。

用法：
    .venv/bin/python tools/web_live_test.py [秒数，默认 60] [Ollama 模型，默认 qwen3.5:2b]

会弹出一个 Chrome 窗口自动开始上课。需要有人对着麦克风连着念一段课堂内容（最好带上课件里的术语）。
代理取环境变量（Chrome 不认，要显式传），本机页面不走代理。Ollama 要允许网页访问（真正的 Ollama 在 11436）。
"""
import json
import os
from http.server import ThreadingHTTPServer
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.browser_live_test import WS  # noqa: E402
from tools.web_mode_test import Handler  # noqa: E402  只有静态文件和课程包，没有 /api

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
DEBUG_PORT = 9468
PROFILE = Path("/tmp/lecture-audio/chrome-web-live")
OLLAMA = "http://localhost:11436"


def main() -> None:
    seconds = int(sys.argv[1]) if len(sys.argv) > 1 else 60
    model = sys.argv[2] if len(sys.argv) > 2 else "qwen3.5:2b"
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or os.environ.get("HTTP_PROXY") or ""
    proxy_args = [f"--proxy-server={proxy}", "--proxy-bypass-list=<-loopback>"] if proxy else []
    server = http_server = __import__("http.server").server.ThreadingHTTPServer  # noqa: 保证名字存在
    from http.server import ThreadingHTTPServer
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    base = f"http://127.0.0.1:{port}"
    print(f"代理：{proxy or '（无，直连）'}")
    chrome = subprocess.Popen([
        CHROME, "--no-sandbox", "--no-first-run", "--no-default-browser-check", "--window-size=1200,900",
        "--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required",
        f"--remote-debugging-port={DEBUG_PORT}", "--remote-allow-origins=*", *proxy_args,
        f"--user-data-dir={PROFILE}", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        targets = None
        for _ in range(60):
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
            if "exceptionDetails" in r: raise RuntimeError(r["exceptionDetails"].get("exception", {}).get("description", "")[:300])
            return res.get("value")

        ws.call(1, "Page.navigate", {"url": f"{base}/?course=cds701-lec3&pkg={base}/pkgs/cds701-lec3/course_package.json&selftest=web"})
        for _ in range(60):
            time.sleep(0.5)
            if ev("typeof window.__lecture") == "object": break
        # 设置：本地 Ollama
        ev(f"""(() => {{
          const m = window.__lecture;
          document.querySelector('input[name=brain][value=ollama]').checked = true;
          document.querySelector('input[name=brain][value=ollama]').dispatchEvent(new Event('change'));
          document.getElementById('brain-url').value = {json.dumps(OLLAMA)};
          document.getElementById('setup-save').click();
        }})()""")
        time.sleep(3)
        ev(f"document.getElementById('brain-model').value = {json.dumps(model)}; document.getElementById('setup-save').click()")
        time.sleep(2)
        chips = ev("[...document.querySelectorAll('.schip span')].map((s) => s.textContent).join(' | ')")
        print("课前检查：" + chips)
        ws.call(2, "Runtime.evaluate", {"expression": "document.getElementById('setup').hidden = true; window.__lecture.startLive()", "awaitPromise": True})
        print(f"已开始上课，请对着麦克风连着念（约 {seconds} 秒），比如：")
        print("  今天讲监督学习里的分类问题。分类就是给模型很多带标签的例子，让它学会从特征猜类别。和回归不一样，分类的输出是离散的标签。")
        print("  先看决策树，再看朴素贝叶斯。然后讲过拟合：模型把训练样本记得太死，遇到新样本反而分错。")
        t0 = time.time()
        while time.time() - t0 < seconds:
            time.sleep(5)
            snap = ev(SNAPSHOT)
            print(f"[{time.time() - t0:3.0f}s] {snap}")
        ws.call(3, "Runtime.evaluate", {"expression": "window.__lecture.stopLive()", "awaitPromise": True})
        time.sleep(1.5)
        print("\n小结：" + (ev("document.getElementById('end-stats').innerText") or "").replace("\n", " | "))
        print("字幕：\n" + (ev("[...document.querySelectorAll('#captions .cap')].map((p) => p.textContent).join('\\n')") or ""))
        print("当前讲解点：" + (ev("document.getElementById('point').textContent") or ""))
        print("课上新增节点：" + str(ev("document.querySelectorAll('#tree .st-new').length")))
        ws.sock.close()
    finally:
        chrome.terminate()
        try: chrome.wait(timeout=5)
        except subprocess.TimeoutExpired: chrome.kill()
        httpd.shutdown()


SNAPSHOT = """JSON.stringify({
  status: document.getElementById('live-status').textContent.slice(0, 40),
  clock: document.getElementById('live-clock').textContent,
  captions: document.querySelectorAll('#captions .cap').length,
  last: ([...document.querySelectorAll('#captions .cap')].pop() || {}).textContent || '',
  current: (document.querySelector('#tree .st-current .nt') || {}).textContent || null,
  terms: !document.getElementById('term-card').hidden,
  relations: document.querySelectorAll('#relations .rel').length,
  slide: document.getElementById('slide-no').textContent,
})"""

if __name__ == "__main__":
    main()
