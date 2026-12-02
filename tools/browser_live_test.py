"""用真实浏览器检查“上课”模式：假麦克风播放测试音频 → 页面采音 → 本地程序 → 推送回页面。

用法（先启动服务）：
    .venv/bin/python tools/browser_live_test.py [音频.wav]

Chrome 的假麦克风直接读一个 wav 当作麦克风输入，所以整条链路和真上课完全一样，
只是不需要人对着麦克风说话。通过 Chrome 调试协议控制页面、读取页面状态、截图。
"""
import base64
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
BASE = "http://localhost:8765"
PORT = 9333
OUT = Path("/tmp/lecture-audio/shots")
AUDIO = sys.argv[1] if len(sys.argv) > 1 else "/tmp/lecture-audio/t1.wav"
# 课件大纲本身的节点数：回放拉到最后时，大纲至少要有这么多（加上课上新增的只多不少）
def _course_nodes():
    def count(items):
        return sum(1 + count(x.get("children", [])) for x in items)
    pkg = Path(__file__).resolve().parent.parent / "data" / "cds701-lec3" / "course_package.json"
    return count(json.loads(pkg.read_text())["outline"])


COURSE_NODES = _course_nodes()


class WS:
    """够用的最小 WebSocket 客户端：握手、发文本帧、收文本帧。"""

    def __init__(self, url):
        u = urlparse(url)
        self.sock = socket.create_connection((u.hostname, u.port), timeout=120)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET {u.path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\nUpgrade: websocket\r\n"
                          f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.sock.recv(4096)
        assert b" 101 " in buf.split(b"\r\n")[0], buf[:200]
        self.buf = buf.split(b"\r\n\r\n", 1)[1]
        self.events = []

    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(1 << 16)
            if not chunk:
                raise ConnectionError("连接被关闭")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, obj):
        data = json.dumps(obj).encode("utf-8")
        mask = os.urandom(4)
        head = bytearray([0x81])
        if len(data) < 126:
            head.append(0x80 | len(data))
        elif len(data) < 65536:
            head.append(0x80 | 126)
            head += len(data).to_bytes(2, "big")
        else:
            head.append(0x80 | 127)
            head += len(data).to_bytes(8, "big")
        head += mask
        self.sock.sendall(bytes(head) + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _recv(self):
        message = b""
        while True:
            b1, b2 = self._read(2)
            n = b2 & 0x7F
            if n == 126:
                n = int.from_bytes(self._read(2), "big")
            elif n == 127:
                n = int.from_bytes(self._read(8), "big")
            mask = self._read(4) if b2 & 0x80 else None
            payload = self._read(n)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            opcode = b1 & 0x0F
            if opcode == 0x8:
                raise ConnectionError("连接被关闭")
            if opcode == 0x9:  # ping
                self.sock.sendall(bytes([0x8A, 0x80]) + b"\x00\x00\x00\x00")
                continue
            if opcode == 0xA:
                continue
            message += payload
            if b1 & 0x80:
                return message

    def call(self, ident, method, params=None):
        self.send({"id": ident, "method": method, "params": params or {}})
        while True:
            msg = json.loads(self._recv())
            if msg.get("id") == ident:
                if "error" in msg:
                    raise RuntimeError(msg["error"])
                return msg.get("result", {})
            self.events.append(msg)


SNAPSHOT = """JSON.stringify({
  mode: document.querySelector('#tab-live').classList.contains('on') ? 'live' : 'replay',
  clock: document.querySelector('#live-clock').textContent,
  status: document.querySelector('#live-status').textContent,
  button: document.querySelector('#btn-live').textContent,
  captions: [...document.querySelectorAll('#captions .cap')].map((p) => p.textContent).slice(-2),
  captionCount: document.querySelectorAll('#captions .cap').length,
  current: (document.querySelector('#tree .st-current .nt') || {}).textContent || null,
  point: document.querySelector('#point').textContent.slice(0, 50),
  newNodes: document.querySelectorAll('#tree .st-new').length,
  speechNodes: document.querySelectorAll('#tree .src-speech').length,
  slide: document.querySelector('#slide-no').textContent,
  vu: document.querySelector('#vu-bar').style.width,
  terms: !document.querySelector('#term-card').hidden,
  relations: document.querySelectorAll('#relations .rel').length,
  chips: [...document.querySelectorAll('.schip')].map((c) => c.className.replace('schip ', '') + ':' + c.querySelector('span').textContent.slice(0, 26)),
  endPanel: !document.querySelector('#end-panel').hidden,
  endStats: [...document.querySelectorAll('#end-stats li')].map((li) => li.textContent).join(' | '),
  marks: document.querySelectorAll('#marks li[data-i]').length,
})"""


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    url = f"{BASE}/?course=cds701-lec3&selftest=resume"
    # 上一轮测试如果没收尾，服务端可能还留着一节“正在上”的课，先结束掉
    try:
        state = json.loads(urllib.request.urlopen(f"{BASE}/api/live/state?since=999999", timeout=5).read())
        if state.get("running"):
            req = urllib.request.Request(f"{BASE}/api/live/stop", data=b"{}", headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=120).read()
            print("已结束上一轮遗留的课")
    except OSError as exc:
        sys.exit(f"连不上本地程序（{BASE}）：{exc}")

    # 每次都用全新的浏览器用户目录：上一轮记住的模式、权限不能带到这一轮
    profile = Path("/tmp/lecture-audio/chrome-profile")
    if profile.exists():
        subprocess.run(["rm", "-rf", str(profile)], check=False)   # 只删测试自己的临时目录
    chrome = subprocess.Popen([
        CHROME, "--headless=new", "--no-sandbox", "--disable-gpu", "--in-process-gpu",
        f"--remote-debugging-port={PORT}", "--remote-allow-origins=*", "--window-size=1440,980",
        "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
        f"--use-file-for-fake-audio-capture={AUDIO}", "--autoplay-policy=no-user-gesture-required",
        f"--user-data-dir={profile}", "about:blank",
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    failures = []

    def expect(name, ok, detail=""):
        print(f"  {'通过' if ok else '失败'}  {name}" + (f"：{detail}" if detail else ""))
        if not ok:
            failures.append(name)

    try:
        target = None
        for _ in range(60):
            try:
                tabs = json.loads(urllib.request.urlopen(f"http://localhost:{PORT}/json", timeout=2).read())
                target = next((t for t in tabs if t["type"] == "page"), None)
                if target:
                    break
            except OSError:
                pass
            time.sleep(0.5)
        ws = WS(target["webSocketDebuggerUrl"])
        ws.call(1, "Runtime.enable")
        ws.call(2, "Page.enable")
        ws.call(3, "Log.enable")
        ws.call(4, "Page.navigate", {"url": url})

        def shot(name):
            data = ws.call(100 + int(time.time() * 1000) % 100000, "Page.captureScreenshot", {"format": "png"})
            (OUT / f"{name}.png").write_bytes(base64.b64decode(data["data"]))

        def snap():
            res = ws.call(200 + int(time.time() * 1000) % 100000, "Runtime.evaluate", {"expression": SNAPSHOT, "returnByValue": True})
            return json.loads(res["result"]["value"])

        def evaluate(expr):
            res = ws.call(900 + int(time.time() * 1000) % 100000, "Runtime.evaluate", {"expression": expr, "returnByValue": True})
            if "exceptionDetails" in res:
                detail = res["exceptionDetails"]
                raise AssertionError(f"页面脚本报错：{detail.get('text')} {json.dumps(detail.get('exception', {}).get('description', ''))[:300]}")
            return res["result"].get("value")

        def errors():
            out = []
            for e in ws.events:
                if e.get("method") == "Runtime.exceptionThrown":
                    out.append(e["params"]["exceptionDetails"].get("text", "") + " " + json.dumps(e["params"]["exceptionDetails"].get("exception", {}).get("description", ""))[:200])
                if e.get("method") == "Log.entryAdded" and e["params"]["entry"]["level"] == "error":
                    text = e["params"]["entry"]["text"]
                    if "beforeunload" in text:
                        continue  # 自动刷新页面时 Chrome 拦截“确认离开”提示，不是错误
                    out.append(f"{text[:120]} {e['params']['entry'].get('url', '')[-60:]}")
            ws.events.clear()
            return out

        def wait_for(name, check, limit):
            waited = 0
            while waited < limit:
                if check(snap()):
                    return True
                time.sleep(2)
                waited += 2
            return False

        time.sleep(3)
        # 课前检查：麦克风测试（假麦克风当输入）
        ws.call(299, "Runtime.evaluate", {"expression": "window.__lecture.micTestStart()", "awaitPromise": True})
        time.sleep(5)
        ws.call(297, "Runtime.evaluate", {"expression": "window.__lecture.micTestStop()", "awaitPromise": True})
        time.sleep(4)
        res = json.loads(evaluate("JSON.stringify({micChip: document.querySelector('.schip[data-sec=mic] span').textContent,"
            " micState: document.querySelector('.schip[data-sec=mic]').className, result: document.querySelector('#mic-result').textContent,"
            " replayHidden: document.querySelector('#replay-controls').hidden, replayShown: getComputedStyle(document.querySelector('#replay-controls')).display})"))
        mic = res
        print("\n[麦克风测试]", mic)
        expect("麦克风测试识别出文字", "可用" in mic["micChip"] and "识别到" in mic["result"], mic["result"][:80])
        expect("上课模式下回放控件不显示", mic["replayHidden"] and mic["replayShown"] == "none", mic["replayShown"])
        shot("live-00-mic")

        # 开始上课；假麦克风从头播放音频
        ws.call(295, "Runtime.evaluate", {"expression": "window.__lecture.startLive()", "awaitPromise": True})
        time.sleep(6)
        s = snap()
        print("\n[开始上课 6 秒]")
        for k in ("mode", "button", "clock", "status", "vu", "chips", "captions"):
            print(f"    {k}: {s[k]}")
        expect("页面处于上课模式", s["mode"] == "live")
        expect("按钮显示上课中", s["button"] == "上课中", s["button"])
        expect("麦克风在收音（音量条有读数）", s["vu"] not in ("", "0%"), s["vu"])
        expect("课已经计时", s["clock"] != "00:00", s["clock"])
        shot("live-01-started")

        # 字幕先出来；第一条结构要等大脑读完、想完（第一次还要把整份大纲读一遍）
        expect("字幕在 40 秒内出现", wait_for("字幕", lambda x: x["captionCount"] > 0, 40), str(snap()["captionCount"]))
        shot("live-02-captions")
        got_structure = wait_for("结构", lambda x: x["current"] is not None, 120)
        s = snap()
        print(f"\n[第一条结构出来时，已上课 {s['clock']}]")
        for k in ("clock", "status", "captionCount", "current", "point", "slide", "captions"):
            print(f"    {k}: {s[k]}")
        expect("大纲里出现高亮节点", got_structure and bool(s["current"]), str(s["current"]))
        expect("当前讲解点有内容", s["point"] != "还没有开始。", s["point"])
        expect("高亮的是课件里合理的章节（不是“神经网络”之类的无关章节）", s["current"] not in ("ANN（人工神经网络）", "ANN 深入"), str(s["current"]))
        shot("live-03-listening")

        # 标记重点、打开解释面板
        ws.call(300, "Runtime.evaluate", {"expression": "document.querySelector('#mark-key').click(); document.querySelector('#mark-confused').click();"})
        time.sleep(1)
        s = snap()
        expect("上课中可以标记重点和没听懂", s["marks"] == 2, str(s["marks"]))

        time.sleep(45)
        s = snap()
        print(f"\n[再过 45 秒，已上课 {s['clock']}]")
        for k in ("clock", "status", "captionCount", "current", "point", "slide", "terms", "relations", "speechNodes", "chips"):
            print(f"    {k}: {s[k]}")
        expect("字幕在持续增加", s["captionCount"] >= 6, str(s["captionCount"]))
        added_nodes = evaluate("[...document.querySelectorAll('#tree .src-speech')].map((n) => n.className.includes('is-aside') ? '（插话）' : n.querySelector('.nt').textContent).join('；')")
        print(f"    课上新增的节点：{added_nodes or '（还没有）'}")
        expect("课件页已定位", s["slide"] != "—", s["slide"])
        shot("live-04-running")

        # 结束上课：第一次点只是确认，第二次才真的结束
        ws.call(301, "Runtime.evaluate", {"expression": "document.querySelector('#btn-end').click()"})
        time.sleep(1)
        expect("第一次点“结束上课”只是确认", snap()["button"] == "上课中")
        ws.call(311, "Runtime.evaluate", {"expression": "document.querySelector('#btn-end').click()"})
        ended = wait_for("结束", lambda x: x["endPanel"] and x["button"] == "开始上课", 90)
        s = snap()
        print("\n[结束上课]")
        for k in ("button", "status", "endPanel", "endStats", "captionCount"):
            print(f"    {k}: {s[k]}")
        expect("按钮回到“开始上课”", s["button"] == "开始上课", s["button"])
        expect("第二次点才真正结束，并弹出小结", ended and s["endPanel"], f"按钮：{s['button']}，状态：{s['status']}")
        expect("小结里有上课时长", "上课时长" in s["endStats"], s["endStats"])
        shot("live-05-ended")
        ws.call(302, "Runtime.evaluate", {"expression": "document.querySelector('#end-close').click()"})

        # 课前检查面板
        ws.call(303, "Runtime.evaluate", {"expression": "window.__lecture.openSetup('mic')", "awaitPromise": True})
        time.sleep(1.5)
        shot("live-06-setup")
        time.sleep(1.5)
        res = json.loads(evaluate("JSON.stringify({hidden: document.querySelector('#setup').hidden, model: document.querySelector('#asr-model').value,"
            " device: document.querySelector('#asr-device').value, brain: document.querySelector('input[name=brain]:checked').value,"
            " brainModel: document.querySelector('#brain-model').value, brainStatus: document.querySelector('#brain-status').textContent,"
            " asrStatus: document.querySelector('#asr-status').textContent, deviceLine: document.querySelector('#device-line').textContent})"))
        setup = res
        print("\n[课前检查面板]")
        for k, v in setup.items():
            print(f"    {k}: {v}")
        expect("面板已打开", setup["hidden"] is False)
        expect("识别模型已加载", "已加载" in setup["asrStatus"], setup["asrStatus"])
        expect("大脑已连接", "已连接" in setup["brainStatus"], setup["brainStatus"])
        expect("表单里有本地模型", bool(setup["brainModel"]), setup["brainModel"])

        # 切到回放：原有功能不能坏
        ws.call(305, "Runtime.evaluate", {"expression": "document.querySelector('#setup-close').click(); window.__lecture.setMode('replay')"})
        time.sleep(1)
        collapsed = snap()
        ws.call(312, "Runtime.evaluate", {"expression":
            "const p = document.querySelector('#progress'); p.value = 1000; p.dispatchEvent(new Event('input'))"})
        time.sleep(1.5)
        res = json.loads(evaluate("JSON.stringify({total: window.__lecture.state.nodes.size,"
            " button: document.querySelector('#btn-play').textContent,"
            " liveHidden: document.querySelector('#live-controls').hidden, pill: document.querySelector('#mode-pill').textContent})"))
        rep = res
        print("\n[切到回放]", rep)
        print(f"    刚切过去时：{collapsed['captionCount']} 句字幕、{len(collapsed['chips'])} 项检查条目（上课用的，回放里不显示）；拉到最后：大纲共 {rep['total']} 个节点")
        expect("回放模式：拉到最后时大纲完整（课件节点 + 课上新增）", rep["total"] >= COURSE_NODES, f"{rep['total']} 个（课件 {COURSE_NODES} 个）")
        expect("上课控制条隐藏", rep["liveHidden"])
        shot("live-07-replay")

        errs = errors()
        expect("页面没有脚本报错", not errs, "; ".join(errs)[:300])

        # 中途刷新页面：应该接回正在进行的课
        ws.call(307, "Page.navigate", {"url": url})
        time.sleep(3)
        ws.call(313, "Runtime.evaluate", {"expression": "window.__lecture.setMode('replay')"})
        ws.call(308, "Runtime.evaluate", {"expression": "window.__lecture.startLive()", "awaitPromise": True})
        # 等真有字幕了再刷新，这样“刷新后字幕还在”才是有内容的检查
        got = wait_for("第二轮字幕", lambda x: x["captionCount"] > 0, 90)
        before = snap()
        expect("第二轮上课字幕出现", got, str(before["captionCount"]))
        ws.call(309, "Page.navigate", {"url": url})
        time.sleep(4)
        time.sleep(1)
        after = snap()
        print("\n[刷新页面接回课堂]")
        for k in ("button", "status", "captionCount", "clock"):
            print(f"    {k}: {before[k]}  →  {after[k]}")
        expect("刷新后按钮变成“继续收音”", after["button"] == "继续收音", after["button"])
        expect("刷新后字幕还在", before["captionCount"] > 0 and after["captionCount"] >= before["captionCount"], f"{before['captionCount']} → {after['captionCount']}")
        expect("刷新时正停在回放页，也会自动回到上课模式", after["mode"] == "live", after["mode"])
        shot("live-08-resumed")
        ws.call(310, "Runtime.evaluate", {"expression": "document.querySelector('#btn-end').click(); document.querySelector('#btn-end').click()"})
        wait_for("结束", lambda x: x["endPanel"], 90)
        errs = errors()
        expect("刷新接回过程没有脚本报错", not errs, "; ".join(errs)[:300])
    finally:
        chrome.terminate()
        try:
            chrome.wait(timeout=5)
        except subprocess.TimeoutExpired:
            chrome.kill()
    print(f"\n截图在 {OUT}")
    print("全部通过" if not failures else f"未通过：{failures}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
