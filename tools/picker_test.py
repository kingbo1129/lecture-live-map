"""换课件面板和上传后的新课页面：截图 + 基本检查。先启动服务。"""
import json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import browser_live_test as B

OUT = B.OUT
failures = []
def expect(name, ok, detail=""):
    print(("  通过  " if ok else "  未通过  ") + name + (f"：{detail}" if detail else ""))
    if not ok: failures.append(name)

def main():
    chrome = B.subprocess.Popen([B.CHROME, "--headless=new", "--no-sandbox", "--disable-gpu", "--in-process-gpu",
        f"--remote-debugging-port={B.PORT}", "--remote-allow-origins=*", "--window-size=1440,980",
        "--user-data-dir=/tmp/lecture-audio/chrome-picker", "about:blank"], stdout=B.subprocess.DEVNULL, stderr=B.subprocess.DEVNULL)
    try:
        target = None
        for _ in range(60):
            try:
                tabs = json.loads(B.urllib.request.urlopen(f"http://localhost:{B.PORT}/json", timeout=2).read())
                target = next((t for t in tabs if t["type"] == "page"), None)
                if target: break
            except OSError: time.sleep(0.5)
        ws = B.WS(target["webSocketDebuggerUrl"]); n = [10]
        def ev(expr, aw=False):
            n[0] += 1
            res = ws.call(n[0], "Runtime.evaluate", {"expression": expr, "awaitPromise": aw, "returnByValue": True})
            if "exceptionDetails" in res: return "页面异常: " + json.dumps(res["exceptionDetails"].get("exception", {}).get("description", ""))[:300]
            return res["result"].get("value")
        def shot(name):
            n[0] += 1
            (OUT / name).write_bytes(B.base64.b64decode(ws.call(n[0], "Page.captureScreenshot", {"format": "png"})["data"]))
        ws.call(1, "Runtime.enable")
        new = json.loads(B.urllib.request.urlopen(f"{B.BASE}/api/courses", timeout=5).read())["courses"]
        new = next(c for c in new if c["id"].startswith("up-"))
        ws.call(4, "Page.navigate", {"url": f"{B.BASE}/?course={new['id']}&selftest=resume"})
        time.sleep(4)
        r = json.loads(ev("JSON.stringify({mode: document.querySelector('#tab-live').classList.contains('on'), replayDisabled: document.querySelector('#tab-replay').classList.contains('disabled'), nodes: window.__lecture.state.nodes.size, title: document.querySelector('#course-title').textContent, current: !!document.querySelector('#tree .node')})"))
        expect("上传的课没有回放，默认停在上课模式", r["mode"] is True, json.dumps(r, ensure_ascii=False))
        expect("回放页签显示为不可用", r["replayDisabled"] is True)
        expect("大纲节点已载入", r["nodes"] >= 20, str(r["nodes"]))
        expect("页面上画出了大纲", r["current"] is True)
        ev("window.__lecture.setMode('replay')")
        time.sleep(0.5)
        expect("没有回放的课切不到回放", ev("document.querySelector('#tab-live').classList.contains('on')") is True)
        shot("live-10-uploaded-course.png")
        ev("document.querySelector('#btn-picker').click()", True)
        time.sleep(1.5)
        expect("换课件面板列出所有课", ev("document.querySelectorAll('#picker-list button[data-course]').length") >= 2, ev("document.querySelector('#picker-list').textContent.slice(0, 120)"))
        shot("live-11-picker.png")
        errs = [e for e in ws.events if e.get("method") == "Runtime.exceptionThrown"]
        expect("页面没有脚本报错", not errs, "; ".join(json.dumps(e)[:200] for e in errs))
    finally:
        chrome.terminate()
    print("全部通过" if not failures else f"未通过：{failures}")
    sys.exit(1 if failures else 0)

if __name__ == "__main__":
    main()
