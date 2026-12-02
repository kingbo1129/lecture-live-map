"""在真实浏览器里验证三档大脑（浏览器自带模型 / 本地 Ollama / 云端接口）都能用。

流程：确认本地助手在跑 → 造一段真实的材料（第 3 讲真实转写的第一批）→ 用无头 Chrome 打开试验台页面 →
逐档“装载”并“试一句”，检查返回的指令是否合格。云端那一档用本机的假服务商（允许网页跨域访问）。

用法：.venv/bin/python tools/web_brain_test.py [要测的档，逗号分隔，默认 web,ollama,cloud]
需要先启动本地助手：.venv/bin/python run.py 8765 --no-open
"""
import json
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.course import load_course  # noqa: E402
from app.live import MIN_CHARS_FOR_BRAIN, LiveSession  # noqa: E402
from app.settings import DEFAULTS  # noqa: E402
from tools.eval_brain import sentences_from_replay  # noqa: E402
from tools.eval_brain_web import CHROME, WS  # noqa: E402

BASE = "http://127.0.0.1:8765"
DEBUG_PORT = 9378
DATA = ROOT / "data" / "cds701-lec3"
TIERS = sys.argv[1].split(",") if len(sys.argv) > 1 else ["web", "ollama", "cloud"]
PROFILE = Path("/tmp/lecture-audio/profile-web-brain")
REAL_NODE_ID = ""  # 假服务商要高亮的真实节点 id，造好材料后填（取大纲里的第一个节点）


def first_batch_context() -> dict:
    course = load_course(DATA.parent, "cds701-lec3")
    rows = sentences_from_replay()
    batch, chars = [], 0
    for row in rows:
        batch.append(row)
        chars += len(row.raw)
        if chars >= MIN_CHARS_FOR_BRAIN:
            break
    with tempfile.TemporaryDirectory() as d:
        session = LiveSession("probe", course, {"asr": {"engine": "cloud", "model": "small", "device": "cpu"},
                                                "brain": DEFAULTS["brain"] | {"engine": "none"}, "language": "zh"}, Path(d))
        session.running = False
        for thread in session.threads[1:]:
            thread.join(timeout=5)
        ctx = session._context(batch)
        session.stop()
    ctx["known_nodes"] = list(ctx["known_nodes"])
    ctx["titles"] = {k: list(v) for k, v in ctx["titles"].items()}
    return ctx


class FakeCloud(BaseHTTPRequestHandler):
    """假的 OpenAI 兼容服务商。允许网页跨域访问，好验证云端这一档的流程；真实服务商不一定允许。"""

    def log_message(self, *args):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST")
        self.end_headers()

    def do_GET(self):
        self._send(200, {"data": [{"id": "fake-model"}]})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        content = json.dumps({"at": REAL_NODE_ID, "point": "老师从树冠与树根的例子引出分类。", "add": [{"id": "tree-example", "parent": REAL_NODE_ID, "title": "例子：树冠与树根"}],
                              "terms": [], "relations": []}, ensure_ascii=False)
        self._send(200, {"choices": [{"message": {"content": content}}], "usage": {"prompt_tokens": 100, "completion_tokens": 40}})


def main() -> None:
    try:
        urllib.request.urlopen(f"{BASE}/brain-lab.html", timeout=5).read()
    except OSError:
        raise SystemExit(f"本地助手没在跑，或它的版本里还没有 brain-lab.html：{BASE}")
    ctx = first_batch_context()
    global REAL_NODE_ID
    REAL_NODE_ID = ctx["outline"][0]["id"]
    passed, failed = [], []

    def check(name, ok, detail=""):
        (passed if ok else failed).append(name)
        print(f"  [{'通过' if ok else '失败'}] {name}" + (f"：{detail}" if detail else ""), flush=True)

    PROFILE.mkdir(parents=True, exist_ok=True)
    chrome = subprocess.Popen([
        CHROME, "--headless=new", "--no-sandbox", "--enable-unsafe-webgpu", "--use-angle=metal", "--no-first-run",
        "--no-default-browser-check", f"--remote-debugging-port={DEBUG_PORT}", "--remote-allow-origins=*",
        f"--user-data-dir={PROFILE}", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    fake = HTTPServer(("127.0.0.1", 0), FakeCloud)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    fake_base = f"http://127.0.0.1:{fake.server_port}/v1"
    try:
        target = None
        for _ in range(120):
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{DEBUG_PORT}/json/new?about:blank", method="PUT")
                target = json.loads(urllib.request.urlopen(req, timeout=3).read())
                break
            except OSError:
                time.sleep(0.5)
        if not target:
            raise SystemExit("Chrome 没起来（调试端口连不上）")
        ws = WS(target["webSocketDebuggerUrl"])
        ws.sock.settimeout(900)
        ws.call("Runtime.enable")
        ws.call("Page.navigate", {"url": f"{BASE}/brain-lab.html"})
        for _ in range(60):
            r = ws.call("Runtime.evaluate", {"expression": "!!(window.__lab && window.__lab.ready)", "returnByValue": True})
            if r.get("result", {}).get("value"):
                break
            time.sleep(0.5)
        else:
            raise SystemExit("试验台页面没加载出来")
        known = set(ctx["known_nodes"])
        for tier in TIERS:
            print(f"\n== {tier}")
            setup = f"document.querySelector('input[name=tier][value={json.dumps(tier)}]').click()"
            if tier == "cloud":
                setup += f"; document.getElementById('provider').value='custom'; document.getElementById('url').value={json.dumps(fake_base)}; document.getElementById('model').value='fake-model'; document.getElementById('key').value='sk-test'"
            if tier == "ollama":
                # 这台机器 11434 端口上是一个不处理跨域的老代理（~/local-llm/ollama-nothink-proxy.py），真正的 Ollama 在 11436。
                # 一般的机器上用默认的 http://localhost:11434 就行。
                setup += "; document.getElementById('ourl').value='http://localhost:11436'; document.getElementById('omodel').value='qwen3.5:2b'"
            ws.call("Runtime.evaluate", {"expression": setup})
            t0 = time.time()
            loaded = ws.call("Runtime.evaluate", {"expression": "window.__lab.load()", "returnByValue": True, "awaitPromise": True}).get("result", {}).get("value") or {}
            ok = bool(loaded.get("ok"))
            check(f"{tier}：装载", ok, f"{loaded.get('msg', '')}（{time.time() - t0:.1f} 秒）")
            if not ok:
                continue
            thought = ws.call("Runtime.evaluate", {"expression": f"window.__lab.think({json.dumps(ctx, ensure_ascii=False)})", "returnByValue": True,
                                                   "awaitPromise": True}).get("result", {}).get("value") or {}
            entry, stats = thought.get("entry"), thought.get("stats") or {}
            # at 可以是已有节点，也可以是这条指令自己新增的节点
            ids = known | {n.get("id") for n in (entry or {}).get("add", [])}
            check(f"{tier}：试一句", bool(entry) and entry.get("at") in ids and bool(entry.get("point")),
                  (f"高亮 {entry.get('at')}，{entry.get('point', '')[:40]}；{thought.get('seconds')} 秒" if entry else str(stats.get("error"))[:200]))
    finally:
        chrome.terminate()
        try:
            chrome.wait(timeout=10)
        except subprocess.TimeoutExpired:
            chrome.kill()
        fake.shutdown()
    print(f"\n通过 {len(passed)}，失败 {len(failed)}" + (f"：{', '.join(failed)}" if failed else ""))
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
