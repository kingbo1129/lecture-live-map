"""调试用：复现“结束上课”的完整过程，每秒打印页面内部状态。用法同 browser_live_test。"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import browser_live_test as B  # noqa: E402

STATE = """JSON.stringify({
  button: document.querySelector('#btn-live').textContent, disabled: document.querySelector('#btn-live').disabled,
  endBtn: document.querySelector('#btn-end').textContent,
  status: document.querySelector('#live-status').textContent,
  endPanel: !document.querySelector('#end-panel').hidden,
  running: window.__lecture.live.running, mic: !!window.__lecture.live.mic, session: window.__lecture.live.session,
  marks: window.__lecture.state.marks.length,
  tail: window.__lecture.live.events.slice(-4).map((e) => e.type + (e.status ? ':' + e.status : '')),
  toast: (document.querySelector('#toast').hidden ? '' : document.querySelector('#toast').textContent),
})"""


def main():
    B.main_steps = None
    chrome = B.subprocess.Popen([
        B.CHROME, "--headless=new", "--no-sandbox", "--disable-gpu", "--in-process-gpu",
        f"--remote-debugging-port={B.PORT}", "--remote-allow-origins=*", "--window-size=1440,980",
        "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
        f"--use-file-for-fake-audio-capture={B.AUDIO}", "--autoplay-policy=no-user-gesture-required",
        "--user-data-dir=/tmp/lecture-audio/chrome-debug", "about:blank",
    ], stdout=B.subprocess.DEVNULL, stderr=B.subprocess.DEVNULL)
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
        ws.call(1, "Runtime.enable")
        ws.call(4, "Page.navigate", {"url": f"{B.BASE}/?course=cds701-lec3&selftest=resume"})
        n = [10]

        def ev(expr, await_promise=False):
            n[0] += 1
            res = ws.call(n[0], "Runtime.evaluate", {"expression": expr, "awaitPromise": await_promise, "returnByValue": True})
            if "exceptionDetails" in res:
                return "页面异常: " + json.dumps(res["exceptionDetails"].get("exception", {}).get("description", ""))[:300]
            return res["result"].get("value")

        time.sleep(3)
        ev("window.__lecture.startLive()", True)
        time.sleep(40)
        ev("document.querySelector('#mark-key').click(); document.querySelector('#mark-confused').click()")
        print("点第一次：", ev("document.querySelector('#btn-end').click()"))
        time.sleep(1)
        print("点第二次：", ev("document.querySelector('#btn-end').click()"))
        for i in range(45):
            row = json.loads(ev(STATE))
            print(f"{i:2d}s 按钮[{row['button']}{',禁用' if row['disabled'] else ''}] 结束钮[{row['endBtn']}] 小结={row['endPanel']} "
                  f"running={row['running']} mic={row['mic']} marks={row['marks']} session=…{str(row['session'])[-6:]}\n"
                  f"     状态: {row['status']} | 末尾事件: {row['tail']} | 提示: {row['toast']}")
            if row["endPanel"] and not row["disabled"] and row["button"] == "开始上课":
                break
            time.sleep(1)
        errs = []
        for e in ws.events:
            if e.get("method") == "Runtime.exceptionThrown":
                errs.append(json.dumps(e["params"]["exceptionDetails"].get("exception", {}).get("description", ""))[:400])
        print("页面异常：", errs or "无")
    finally:
        chrome.terminate()


if __name__ == "__main__":
    main()
