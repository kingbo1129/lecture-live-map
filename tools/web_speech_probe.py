"""浏览器自带语音识别（Web Speech API）实测：无头 Chrome 用假麦克风播放一段合成的中文课堂音频，
页面用 webkitSpeechRecognition 识别，把结果和错误记下来。

用法：
    .venv/bin/python tools/make_test_audio.py 片段.txt /tmp/lecture-audio/t1.wav   # 先生成测试音频
    .venv/bin/python tools/web_speech_probe.py [音频.wav] [识别秒数，默认 45]

背景：Chrome / Edge 的网页语音识别要把声音上传到谷歌的服务器；Safari 在 macOS 上走苹果的识别。
这个脚本只测 Chrome（能自动化）。Safari 需要真人在设置里打开“允许远程自动化”后用 safaridriver，或手动试。
"""
import base64
import http.server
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

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
DEBUG_PORT = 9444
PROFILE = Path("/tmp/lecture-audio/chrome-speech")

PAGE = """<!doctype html><meta charset="utf-8"><title>speech probe</title>
<script>
window.log = [];
const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
if (!SR) { window.log.push({error: "no-api"}); }
else {
  const r = new SR();
  r.lang = "zh-CN"; r.continuous = true; r.interimResults = true;
  r.onstart = () => window.log.push({ev: "start", t: Date.now()});
  r.onerror = (e) => window.log.push({ev: "error", code: e.error, msg: e.message || "", t: Date.now()});
  window.restarts = 0;
  r.onend = () => { window.log.push({ev: "end", t: Date.now()}); if (window.auto && window.restarts < 30) { window.restarts++; try { r.start(); } catch (e) { window.log.push({ev: "re-error", msg: String(e)}); } } };
  r.onresult = (e) => {
    for (let i = e.resultIndex; i < e.results.length; i++) {
      window.log.push({ev: "result", final: e.results[i].isFinal, text: e.results[i][0].transcript, t: Date.now()});
    }
  };
  window.rec = r;
  // 顺便量一下麦克风有没有声音进来（每秒记一次平均音量）
  window.levels = [];
  navigator.mediaDevices.getUserMedia({audio: true}).then((stream) => {
    const ctx = new AudioContext();
    const src = ctx.createMediaStreamSource(stream);
    const an = ctx.createAnalyser(); an.fftSize = 2048;
    src.connect(an); const buf = new Float32Array(an.fftSize);
    setInterval(() => { an.getFloatTimeDomainData(buf); let s = 0; for (const x of buf) s += x * x; window.levels.push(Math.round(Math.sqrt(s / buf.length) * 10000)); }, 1000);
  }).catch((e) => window.log.push({ev: "mic-error", msg: String(e)}));
  // 先把麦克风打开暖一下再开始识别；auto = 1 时结束后自动重新开始（上课时就是这样用的）
  window.grab = (seconds) => new Promise(async (ok) => {
    const stream = await navigator.mediaDevices.getUserMedia({audio: true});
    const rec = new MediaRecorder(stream); const chunks = [];
    rec.ondataavailable = (e) => chunks.push(e.data);
    rec.onstop = async () => { const buf = new Uint8Array(await new Blob(chunks).arrayBuffer()); let bin = ""; for (let i = 0; i < buf.length; i += 32768) bin += String.fromCharCode(...buf.subarray(i, i + 32768)); window.recB64 = btoa(bin); ok(buf.length); };
    rec.start(); setTimeout(() => rec.stop(), seconds * 1000); });
  window.begin = (auto) => new Promise((ok) => { window.auto = auto === 1;
    navigator.mediaDevices.getUserMedia({audio: true}).then(() => setTimeout(() => { r.start(); ok("started"); }), Number(window.warm || 0)).catch(() => { r.start(); ok("started-nowarm"); }); });
  window.snap = () => JSON.stringify({log: window.log, levels: window.levels.slice(-6), restarts: window.restarts});
}
</script>
<body>speech probe</body>
"""


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = PAGE.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main() -> None:
    audio = sys.argv[1] if len(sys.argv) > 1 else "/tmp/lecture-audio/t1.wav"
    seconds = int(sys.argv[2]) if len(sys.argv) > 2 else 45
    if not Path(audio).exists():
        sys.exit(f"找不到音频：{audio}")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]

    # Chrome 在 macOS 上不看 HTTP_PROXY 环境变量，只认系统代理；把环境里的代理显式传给它（识别要经过代理）
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or os.environ.get("HTTP_PROXY") or ""
    proxy_args = [f"--proxy-server={proxy}"] if proxy else []
    extra = [f for f in os.environ.get("FLAGS", "").split() if f]  # 调试用：额外 Chrome 参数
    print(f"代理：{proxy or '（无，直连）'}", "附加参数：", extra)

    chrome = subprocess.Popen([
        CHROME, *([] if os.environ.get("HEADED") else ["--headless=new"]), "--no-sandbox", "--disable-gpu", "--in-process-gpu",
        *([] if os.environ.get("REALMIC") else ["--use-fake-device-for-media-stream", f"--use-file-for-fake-audio-capture={audio}"]),
        "--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required",
        "--no-first-run", "--no-default-browser-check", f"--remote-debugging-port={DEBUG_PORT}", "--remote-allow-origins=*",
        *proxy_args, *extra, f"--user-data-dir={PROFILE}", f"http://127.0.0.1:{port}/"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        targets = None
        for _ in range(50):
            try:
                targets = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{DEBUG_PORT}/json", timeout=2).read())
                if any(t.get("type") == "page" for t in targets):
                    break
            except OSError:
                pass
            time.sleep(0.3)
        page = next(t for t in targets if t.get("type") == "page")
        ws = WS(page["webSocketDebuggerUrl"])
        time.sleep(1.5)
        speaker = None
        if os.environ.get("REALMIC"):  # 真麦克风：同时让系统语音合成把这段话念出来，从扬声器进麦克风
            speaker = subprocess.Popen(["say", "-v", "Tingting", "-f", "/tmp/lecture-audio/frag.txt"])
        ready = ws.call(1, "Runtime.evaluate", {"expression": "JSON.stringify({api: typeof window.rec, https: location.protocol})", "returnByValue": True})
        print("页面：", ready.get("result", {}).get("value"))
        grab = None
        if os.environ.get("GRAB"):
            grab = ws.call(9, "Runtime.evaluate", {"expression": f"window.grab && window.grab({min(12, seconds)})", "awaitPromise": True})
            print("录音字节数：", grab.get("result", {}).get("value"))
        begun = ws.call(2, "Runtime.evaluate", {"expression": f"window.begin && window.begin({os.environ.get('AUTO', '1')})", "awaitPromise": True})
        print("开始：", json.dumps(begun, ensure_ascii=False)[:300])
        t0 = time.time()
        last = ""
        while time.time() - t0 < seconds:
            time.sleep(2)
            got = ws.call(int(time.time() * 10) % 100000, "Runtime.evaluate", {"expression": "window.snap()", "returnByValue": True})
            last = got.get("result", {}).get("value", "")
        if grab is not None:
            b64 = ws.call(3, "Runtime.evaluate", {"expression": "window.recB64 || ''", "returnByValue": True}).get("result", {}).get("value", "")
            Path("/tmp/lecture-audio/grab.webm").write_bytes(base64.b64decode(b64)) if b64 else None
        ws.sock.close()
    finally:
        if speaker is not None:
            speaker.terminate()
        chrome.terminate()
        try:
            chrome.wait(timeout=5)
        except subprocess.TimeoutExpired:
            chrome.kill()
        server.shutdown()

    data = json.loads(last or "{}")
    events, levels = data.get("log", []), data.get("levels", [])
    print("麦克风最近几秒的音量（0–10000）：", levels, "自动重启次数：", data.get("restarts"))
    errors = [e for e in events if e.get("ev") == "error"]
    finals = [e["text"] for e in events if e.get("ev") == "result" and e.get("final")]
    interim = [e["text"] for e in events if e.get("ev") == "result" and not e.get("final")]
    print(f"识别 {seconds} 秒：开始事件 {sum(1 for e in events if e.get('ev') == 'start')} 个，结束事件 {sum(1 for e in events if e.get('ev') == 'end')} 个")
    print(f"错误 {len(errors)} 个：" + "; ".join(f"{e.get('code')} {e.get('msg', '')}" for e in errors[:5]))
    print(f"最终结果 {len(finals)} 条，临时结果 {len(interim)} 条")
    for line in finals[:20]:
        print("  ", repr(line))
    for line in interim[-8:]:
        print("  （临时）", repr(line[:200]))
    t0 = min((e.get("t", 0) for e in events), default=0)
    print("时间线：" + "; ".join(f"{e.get('ev')}{('/' + str(e.get('code'))) if e.get('code') else ''}@{(e.get('t', t0) - t0) / 1000:.1f}s" for e in events)[:1500])
    return events


if __name__ == "__main__":
    main()
