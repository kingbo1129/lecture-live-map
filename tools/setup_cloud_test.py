"""课前检查面板里的“云端大模型”一栏：用本机假服务商走一遍填写、保存、读取模型、测试、清除密钥。
用法：先启动服务，再 .venv/bin/python tools/setup_cloud_test.py
"""
import json
import sys
import threading
import time
from http.server import HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "tools"))
import browser_live_test as B  # noqa: E402
from test_brain_cloud import Fake  # noqa: E402


def main():
    # 测试会改真实设置，结束后原样放回（页面拿不到密钥原文，但不传 key 就会保持原样，所以放回是忠实的）
    original = json.loads(B.urllib.request.urlopen(f"{B.BASE}/api/settings", timeout=5).read())["settings"]
    original["brain"].pop("key_set", None)
    srv = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}/v1"
    chrome = B.subprocess.Popen([
        B.CHROME, "--headless=new", "--no-sandbox", "--disable-gpu", "--in-process-gpu",
        f"--remote-debugging-port={B.PORT}", "--remote-allow-origins=*", "--window-size=1440,1100",
        "--user-data-dir=/tmp/lecture-audio/chrome-cloud", "about:blank",
    ], stdout=B.subprocess.DEVNULL, stderr=B.subprocess.DEVNULL)
    failures = []
    try:
        target = None
        for _ in range(60):
            try:
                tabs = json.loads(B.urllib.request.urlopen(f"http://localhost:{B.PORT}/json", timeout=2).read())
                target = next((t for t in tabs if t["type"] == "page"), None)
                if target:
                    break
            except OSError:
                time.sleep(0.5)
        ws = B.WS(target["webSocketDebuggerUrl"])
        n = [10]

        def ev(expr, await_promise=False):
            n[0] += 1
            res = ws.call(n[0], "Runtime.evaluate", {"expression": expr, "awaitPromise": await_promise, "returnByValue": True})
            if "exceptionDetails" in res:
                return "页面异常: " + json.dumps(res["exceptionDetails"].get("exception", {}).get("description", ""))[:300]
            return res["result"].get("value")

        def expect(name, ok, detail=""):
            print(("  通过  " if ok else "  未通过  ") + name + (f"：{detail}" if detail else ""))
            if not ok:
                failures.append(name)

        def status():
            return ev("JSON.stringify({status: document.querySelector('#brain-status').textContent, cls: document.querySelector('#brain-status').className,"
                      " result: document.querySelector('#brain-result').textContent, key: document.querySelector('#cloud-key').placeholder,"
                      " clear: !document.querySelector('#cloud-clear').hidden, provider: document.querySelector('#cloud-provider').value})")

        ws.call(1, "Runtime.enable")
        ws.call(4, "Page.navigate", {"url": f"{B.BASE}/?course=cds701-lec3&selftest=resume"})
        time.sleep(3)
        ev("window.__lecture.openSetup('brain')", True)
        ev("document.querySelector('input[name=brain][value=cloud]').click()")
        time.sleep(0.5)
        expect("选云端后显示云端表单、隐藏 Ollama 表单", ev("document.querySelector('#brain-cloud').hidden === false && document.querySelector('#brain-ollama').hidden"))
        ev(f"document.querySelector('#cloud-provider').value = 'custom'; document.querySelector('#cloud-provider').dispatchEvent(new Event('change'));"
           f"document.querySelector('#cloud-url').value = '{base}'; document.querySelector('#cloud-model').value = 'm-big'")
        ev("document.querySelector('#cloud-refresh').click()")
        time.sleep(3)
        st = json.loads(status())
        expect("没填密钥：状态提示“请填 API 密钥”", "密钥" in st["status"] and "bad-text" in st["cls"], st["status"])

        ev(f"document.querySelector('#cloud-key').value = 'sk-good'; document.querySelector('#cloud-refresh').click()")
        time.sleep(3)
        st = json.loads(status())
        expect("填对密钥后读到模型列表", "2 个模型" in st["status"] and "good" in st["cls"], st["status"])
        expect("保存后密钥框不回显、显示“已保存”", "已保存" in st["key"] and st["clear"] is True, st["key"])
        ev("document.querySelector('#brain-test').click()")
        time.sleep(4)
        st = json.loads(status())
        expect("测试大脑走云端并成功", "归到「" in st["result"] and "good" in st["cls"], st["result"])
        out = Path("/tmp/lecture-audio/shots/live-09-cloud.png")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(B.base64.b64decode(ws.call(21, "Page.captureScreenshot", {"format": "png"})["data"]))
        print("截图：", out)

        ev("document.querySelector('#cloud-clear').click()")
        time.sleep(3)
        st = json.loads(status())
        expect("清除密钥后回到“请填 API 密钥”", "密钥" in st["status"], st["status"])
        saved = json.loads(B.urllib.request.urlopen(f"{B.BASE}/api/settings", timeout=5).read())["settings"]["brain"]
        expect("服务端确实不再保存密钥", saved["key"] == "" and "key_set" not in saved, json.dumps(saved, ensure_ascii=False))
        errs = [e for e in ws.events if e.get("method") == "Runtime.exceptionThrown"]
        expect("页面没有脚本报错", not errs, "; ".join(json.dumps(e)[:200] for e in errs))
    finally:
        chrome.terminate()
        srv.shutdown()
        req = B.urllib.request.Request(f"{B.BASE}/api/settings", data=json.dumps(original).encode("utf-8"), headers={"Content-Type": "application/json"})
        B.urllib.request.urlopen(req, timeout=10).read()
    print("全部通过" if not failures else f"未通过：{failures}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
