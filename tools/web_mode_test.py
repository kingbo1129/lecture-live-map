"""网页版（没有本地助手）的页面验证：用一个只有静态文件的地址打开页面，确认——
没有把本地助手认出来、课程包从网址装进来、课前检查显示三档、设置保存、“测试大脑”能连上本地 Ollama、开始/结束上课的流程走得通。

用法：
    .venv/bin/python tools/web_mode_test.py [Ollama 模型，默认 qwen3.5:2b]

需要一个能跨域访问的 Ollama（真正的 Ollama 在 http://localhost:11436，允许本机网页访问）。
假麦克风配合浏览器自带识别不可靠，所以这里只验证“开始上课 → 停止 → 小结”的流程，不看识别结果。
"""
import http.server
import json
import mimetypes
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.browser_live_test import WS  # noqa: E402

WEB = ROOT / "web"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
DEBUG_PORT = 9466
PROFILE = Path("/tmp/lecture-audio/chrome-web-mode")
OLLAMA = "http://localhost:11436"
MODEL = sys.argv[1] if len(sys.argv) > 1 else "qwen3.5:2b"


class Handler(http.server.BaseHTTPRequestHandler):
    """只有静态文件，没有任何 /api：页面应该认出“没有本地助手”。"""

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/api/settings":
            self.send_response(404); self.end_headers(); self.wfile.write(b"{}"); return
        if path.startswith("/pkgs/"):
            name = path[len("/pkgs/"):]
            target = (ROOT / "data" / name.split("/")[0] / "course_package.json").resolve()
            if not str(target).startswith(str(ROOT / "data")) or not target.is_file():
                self.send_response(404); self.end_headers(); return
            body = target.read_bytes(); ctype = "application/json"
        else:
            rel = "index.html" if path in ("/", "") else path.lstrip("/")
            target = (WEB / rel).resolve()
            if not str(target).startswith(str(WEB)) or not target.is_file():
                self.send_response(404); self.end_headers(); return
            body = target.read_bytes()
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or "javascript" in ctype: ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main() -> None:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}"
    url = f"{base}/?course=cds701-lec3&pkg={base}/pkgs/cds701-lec3/course_package.json&selftest=web"
    chrome = subprocess.Popen([
        CHROME, "--headless=new", "--no-sandbox", "--disable-gpu", "--in-process-gpu",
        "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required",
        "--no-first-run", "--no-default-browser-check", f"--remote-debugging-port={DEBUG_PORT}", "--remote-allow-origins=*",
        f"--user-data-dir={PROFILE}", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    bad = []
    def check(name, ok, detail=""):
        print(("通过  " if ok else "失败  ") + name + (f"  ({detail})" if detail else ""))
        if not ok: bad.append(name)
    try:
        targets = None
        for _ in range(50):
            try:
                targets = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{DEBUG_PORT}/json", timeout=2).read())
                if any(t.get("type") == "page" for t in targets): break
            except OSError: pass
            time.sleep(0.3)
        page = next(t for t in targets if t.get("type") == "page")
        ws = WS(page["webSocketDebuggerUrl"])
        def ev(expr, await_promise=False):
            r = ws.call(int(time.time() * 1000) % 1000000, "Runtime.evaluate", {"expression": expr, "awaitPromise": await_promise, "returnByValue": True})
            res = r.get("result", {})
            if "exceptionDetails" in r: return "异常：" + json.dumps(r["exceptionDetails"].get("exception", {}).get("description", ""))[:300]
            return res.get("value")
        ws.call(1, "Page.navigate", {"url": url})
        for _ in range(60):
            time.sleep(0.5)
            state = ev("JSON.stringify({title: document.title, ready: typeof window.__lecture !== 'undefined', failed: document.body.innerText.slice(0, 60)})")
            if state and '"ready":true' in state: break
            if state and "页面加载失败" in state: break
        check("页面加载", state and '"ready":true' in state, state)
        check("课程包装进来（46 个节点）", ev("window.__lecture.state.nodes.size") == 46, ev("window.__lecture.state.nodes.size"))
        check("没有把本地助手认出来", ev("document.getElementById('radio-web').hidden") is False)
        check("设备/识别两块收起", ev("document.getElementById('sec-device').hidden && document.getElementById('sec-asr').hidden") is True)
        chips = ev("[...document.querySelectorAll('.schip span')].map((s) => s.textContent).join(' | ')")
        for _ in range(20):
            time.sleep(0.5)
            chips = ev("[...document.querySelectorAll('.schip span')].map((s) => s.textContent).join(' | ')")
            if "检查中" not in chips: break
        check("课前检查三项有说明", "浏览器版" in chips and "浏览器自带识别" in chips, chips)
        # 设置：选本地 Ollama 并填地址
        ev("document.querySelector('input[name=brain][value=ollama]').checked = true; document.querySelector('input[name=brain][value=ollama]').dispatchEvent(new Event('change'))")
        ev("document.getElementById('brain-url').value = %r" % OLLAMA)
        ws.call(2, "Runtime.evaluate", {"expression": "document.getElementById('setup-save').click()"})
        time.sleep(4)
        saved = ev("JSON.parse(localStorage.getItem('lecture-web-settings')).brain")
        check("设置保存在浏览器里", saved and saved["engine"] == "ollama" and saved["ollama_url"] == OLLAMA, saved)
        status = ev("document.getElementById('brain-status').textContent")
        check("课前检查连上 Ollama", "连" in status or "模型" in status, status)
        # 读模型列表并选一个
        ws.call(31, "Runtime.evaluate", {"expression": "document.getElementById('brain-refresh').click()"})
        for _ in range(30):
            time.sleep(0.5)
            opts = ev("document.getElementById('brain-model').innerHTML")
            if opts and "qwen" in opts: break
        ev(f"document.getElementById('brain-model').value = {json.dumps(MODEL)}; document.querySelector('input[name=brain][value=ollama]').checked = true; document.querySelector('input[name=brain][value=ollama]').dispatchEvent(new Event('change'))")
        ws.call(32, "Runtime.evaluate", {"expression": "document.getElementById('setup-save').click()"})
        time.sleep(3)
        check("选好了 Ollama 模型", ev("JSON.parse(localStorage.getItem('lecture-web-settings')).brain.ollama_model") == MODEL, opts[:200])
        # 测试大脑
        ws.call(3, "Runtime.evaluate", {"expression": "document.getElementById('brain-test').click()"})
        for _ in range(60):
            time.sleep(1)
            out = ev("document.getElementById('brain-result').textContent")
            if out and not out.startswith("大脑正在想"): break
        check("测试大脑（本地 Ollama 2B）", out.startswith("耗时"), out[:160])
        # 开始上课 → 结束
        ws.call(4, "Runtime.evaluate", {"expression": "window.__lecture.startLive()", "awaitPromise": True})
        time.sleep(3)
        check("上课中（按钮变灰）", ev("document.getElementById('btn-live').textContent") == "上课中", ev("document.getElementById('btn-live').textContent"))
        live_status = ev("document.getElementById('live-status').textContent")
        toast_text = ev("(document.getElementById('toast').textContent || '') + ' / ' + (document.getElementById('toast').hidden)")
        print("   提示：" + str(toast_text)[:300])
        check("状态是正在听", "听" in live_status, live_status)
        check("没有回放页签", ev("document.getElementById('tab-replay').classList.contains('disabled')") is True)
        ws.call(5, "Runtime.evaluate", {"expression": "window.__lecture.stopLive()", "awaitPromise": True})
        time.sleep(1.5)
        check("小结面板出现", ev("!document.getElementById('end-panel').hidden") is True)
        check("小结有上课时长", "上课时长" in (ev("document.getElementById('end-stats').textContent") or ""))
        check("刷新后不会接回已结束的课", ev("localStorage.getItem('lecture-web-session:cds701-lec3')") is None)
        # 没有课程包时提示
        ws.call(6, "Page.navigate", {"url": f"{base}/?course=nope&selftest=web"})
        for _ in range(40):
            time.sleep(0.5)
            if ev("typeof window.__lecture !== 'undefined'"): break
        time.sleep(0.8)
        check("没有课程包时自动弹出打开课程包", ev("!document.getElementById('picker').hidden && !document.getElementById('picker-upload-web').hidden") is True)
        ws.sock.close()
    finally:
        chrome.terminate()
        try: chrome.wait(timeout=5)
        except subprocess.TimeoutExpired: chrome.kill()
        server.shutdown()
    print(("\n网页版验证：全部通过" if not bad else f"\n网页版验证：{len(bad)} 项失败：" + "；".join(bad)))
    raise SystemExit(1 if bad else 0)


if __name__ == "__main__":
    main()
