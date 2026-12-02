"""用无头 Chrome 打开测试页，等它跑完，把页面里记下的结果打印出来。

用法：python drive.py [查询串，如 model=Qwen3-4B-q4f16_1-MLC&chars=300,2500] [最长等待秒数]
结果同时写到 result-<模型名>.log。
"""
import base64
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
HTTP_PORT, DEBUG_PORT = 8791, 9377
query = sys.argv[1] if len(sys.argv) > 1 else ""
LIMIT = int(sys.argv[2]) if len(sys.argv) > 2 else 1500


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(HERE), **kw)

    def log_message(self, *a):
        pass

    def end_headers(self):
        if not self.path.startswith("/models/"):  # 模型文件要能进浏览器缓存，不能带 no-store
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def guess_type(self, path):
        if path.endswith(".wasm"):
            return "application/wasm"
        return super().guess_type(path)


class WS:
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
        head = bytearray([0x81, 0x80 | (126 if len(data) < 65536 else 127)])
        head += (len(data).to_bytes(2, "big") if len(data) < 65536 else len(data).to_bytes(8, "big")) + mask
        self.sock.sendall(bytes(head) + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv(self):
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
            op = b1 & 0x0F
            if op == 0x8:
                raise ConnectionError("连接被关闭")
            if op == 0x9:
                self.sock.sendall(bytes([0x8A, 0x80]) + b"\x00\x00\x00\x00")
            elif op != 0xA:
                return json.loads(payload)

    def call(self, ident, method, params=None):
        self.send({"id": ident, "method": method, "params": params or {}})
        while True:
            msg = self.recv()
            if msg.get("id") == ident:
                if "error" in msg:
                    raise RuntimeError(msg["error"])
                return msg.get("result", {})


def main():
    model = next((kv.split("=", 1)[1] for kv in query.split("&") if kv.startswith("model=")), "default")
    server = ThreadingHTTPServer(("127.0.0.1", HTTP_PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    profile = HERE / ("profile-" + model)
    chrome = subprocess.Popen([
        CHROME, "--headless=new", "--no-sandbox", "--enable-unsafe-webgpu", "--use-angle=metal", "--no-first-run",
        "--no-default-browser-check", f"--remote-debugging-port={DEBUG_PORT}", "--remote-allow-origins=*",
        "--window-size=1200,900", f"--user-data-dir={profile}", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    lines = []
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
        ws.call(1, "Runtime.enable")
        ws.call(2, "Page.enable")
        ws.call(3, "Page.navigate", {"url": f"http://127.0.0.1:{HTTP_PORT}/index.html?{query}"})
        t0, last = time.time(), 0
        state = {}
        while time.time() - t0 < LIMIT:
            r = ws.call(10, "Runtime.evaluate", {"expression": "JSON.stringify(window.__probe || {})", "returnByValue": True})
            try:
                state = json.loads(r.get("result", {}).get("value") or "{}")
            except ValueError:
                state = {}
            for line in state.get("lines", [])[last:]:
                last += 1
                lines.append(line)
                print(line, flush=True)
            if state.get("done"):
                break
            time.sleep(1.5)
        else:
            print("（超时，页面还没跑完）", flush=True)
    finally:
        chrome.terminate()
        try:
            chrome.wait(timeout=10)
        except subprocess.TimeoutExpired:
            chrome.kill()
        server.shutdown()
    try:
        (HERE / f"result-{model}.log").write_text("\n".join(lines), encoding="utf-8")
    except OSError as exc:  # 沙箱里后台进程的文件访问可能过期，日志已经打印过了，这里失败不影响
        print(f"（结果文件没写成：{exc.__class__.__name__}）", flush=True)


if __name__ == "__main__":
    main()
