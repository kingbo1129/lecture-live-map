"""大脑离线评估（浏览器版）：把真实转写的句子按上课时的方式拼成材料，发给在浏览器里运行的轻量模型，
看它整理得怎么样。和 eval_brain.py 用的是同一批句子、同一套对照，结果可以直接比。

先起一个页面把模型装进浏览器（tools/web-llm-probe/index.html，模型文件要先用 fetch_model.py 下好），
再由这里逐批把材料送过去；不合格重试的流程和其它大脑共用 ChatBrain.think。

用法：
    .venv/bin/python tools/eval_brain_web.py                    # 默认测 Qwen3-1.7B
    EVAL_MODEL=Qwen3-4B-q4f16_1-MLC EVAL_OUT=/tmp/4b.json .venv/bin/python tools/eval_brain_web.py
    .venv/bin/python tools/eval_brain_web.py --sizes            # 不跑模型，只看每批材料有多大

为什么要有 compact：浏览器里的预编译模型上下文只有 4096 tokens，而现在每次发给大脑约 5300 tokens，
所以用 app/live.py 的 compact_context 砍掉一部分；还塞不下的那几批不发给模型，按失败计。
"""
import base64
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.brain import COMPACT_SYSTEM_PROMPT, SYSTEM_PROMPT, ChatBrain  # noqa: E402
from app.course import load_course  # noqa: E402
from app.live import MIN_CHARS_FOR_BRAIN, LiveSentence, LiveSession, build_context, compact_context  # noqa: E402
from app.replay import load_replay  # noqa: E402
from app.settings import DEFAULTS  # noqa: E402
from tools.eval_brain import all_parents, chapter_of, chapter_name, relation_to_reference, sentences_from_replay  # noqa: E402

PROBE_DIR = Path("/tmp/llm-web-probe")
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
HTTP_PORT, DEBUG_PORT = 8792, 9377
DATA = ROOT / "data" / "cds701-lec3"
MODEL = os.environ.get("EVAL_MODEL", "Qwen3-1.7B-q4f16_1-MLC")
OUT = os.environ.get("EVAL_OUT")
# 预编译模型上下文 4096 tokens。实测约 0.47 token/字；精简版系统提示约 1100 字（约 600 tokens），
# 留够输出和一次重试的余量，材料（系统提示以外的部分）最多约 6500 字。
BUDGET_CHARS = int(os.environ.get("EVAL_BUDGET_CHARS", "6500"))
MAX_TOKENS = int(os.environ.get("EVAL_MAX_TOKENS", "320"))
SETTINGS = {"asr": {"engine": "cloud", "model": "small", "device": "cpu"},
            "brain": DEFAULTS["brain"] | {"engine": "none"}, "language": "zh"}


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(PROBE_DIR), **kw)

    def log_message(self, *a):
        pass

    def end_headers(self):
        if not self.path.startswith("/models/"):  # 模型文件要能进浏览器缓存，不能带 no-store
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def guess_type(self, path):
        return "application/wasm" if path.endswith(".wasm") else super().guess_type(path)


class WS:
    """够用的最小 WebSocket 客户端：握手、发文本帧、收文本帧。"""

    def __init__(self, url):
        u = urlparse(url)
        self.sock = socket.create_connection((u.hostname, u.port), timeout=600)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET {u.path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\nUpgrade: websocket\r\n"
                          f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.sock.recv(4096)
        assert b" 101 " in buf.split(b"\r\n")[0], buf[:200]
        self.buf = buf.split(b"\r\n\r\n", 1)[1]
        self.ident = 0

    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(1 << 16)
            if not chunk:
                raise ConnectionError("连接被关闭")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def call(self, method, params=None):
        self.ident += 1
        data = json.dumps({"id": self.ident, "method": method, "params": params or {}}).encode("utf-8")
        mask = os.urandom(4)
        head = bytearray([0x81, 0x80 | (126 if len(data) < 65536 else 127)])
        head += (len(data).to_bytes(2, "big") if len(data) < 65536 else len(data).to_bytes(8, "big")) + mask
        self.sock.sendall(bytes(head) + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))
        while True:
            b1, b2 = self._read(2)
            n = b2 & 0x7F
            if n == 126:
                n = int.from_bytes(self._read(2), "big")
            elif n == 127:
                n = int.from_bytes(self._read(8), "big")
            msk = self._read(4) if b2 & 0x80 else None
            payload = self._read(n)
            if msk:
                payload = bytes(b ^ msk[i % 4] for i, b in enumerate(payload))
            op = b1 & 0x0F
            if op == 0x8:
                raise ConnectionError("连接被关闭")
            if op == 0x9:
                self.sock.sendall(bytes([0x8A, 0x80]) + b"\x00\x00\x00\x00")
                continue
            if op == 0xA:
                continue
            msg = json.loads(payload)
            if msg.get("id") == self.ident:
                if "error" in msg:
                    raise RuntimeError(msg["error"])
                return msg.get("result", {})


class WebBrain(ChatBrain):
    """大脑在浏览器里：把对话送过去，拿回模型的回答。"""

    name = "web"
    # Qwen3 系列默认会先输出一段思考，/no_think 关掉它；别的模型不认这行也不碍事
    system_prompt = "/no_think\n" + COMPACT_SYSTEM_PROMPT

    def __init__(self, ws):
        self.ws = ws

    def _chat(self, messages: list[dict], num_predict: int = 600) -> tuple[str, dict]:
        expr = f"window.ask({json.dumps(messages, ensure_ascii=False)}, {min(num_predict, MAX_TOKENS)})"
        r = self.ws.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
        if r.get("exceptionDetails"):
            raise OSError(str(r["exceptionDetails"].get("exception", {}).get("description", "页面出错"))[:200])
        data = r.get("result", {}).get("value") or {}
        if isinstance(data, str):
            data = json.loads(data)
        if data.get("error"):
            raise OSError(data["error"])
        if len(data.get("content", "")) > 500 or not data.get("content"):
            # 正常回答不到 500 字；更长的多半是刹不住车在重复，留个记录方便查
            print(f"    [回答 {len(data.get('content', ''))} 字，写 {data.get('completion_tokens')} tokens，结尾：{data.get('content', '')[-80:]!r}]", flush=True)
        return data["content"], {"read_tokens": data.get("prompt_tokens", 0), "write_tokens": data.get("completion_tokens", 0)}


def start_browser(model: str):
    """起本地服务器和无头 Chrome，打开装着模型的页面，等模型装好。"""
    server = ThreadingHTTPServer(("127.0.0.1", HTTP_PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    profile = PROBE_DIR / f"profile-eval-{model}"
    chrome = subprocess.Popen([
        CHROME, "--headless=new", "--no-sandbox", "--enable-unsafe-webgpu", "--use-angle=metal", "--no-first-run",
        "--no-default-browser-check", f"--remote-debugging-port={DEBUG_PORT}", "--remote-allow-origins=*",
        f"--user-data-dir={profile}", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
        ws.call("Runtime.enable")
        ws.call("Page.navigate", {"url": f"http://127.0.0.1:{HTTP_PORT}/index.html?model={model}&eval=1"})
        t0 = time.time()
        while time.time() - t0 < 900:
            r = ws.call("Runtime.evaluate", {"expression": "JSON.stringify(window.__engine_state || {})", "returnByValue": True})
            try:
                state = json.loads(r.get("result", {}).get("value") or "{}")
            except ValueError:
                state = {}
            if state.get("error"):
                raise SystemExit(f"模型装不进浏览器：{state['error'][:300]}")
            if state.get("ready"):
                print(f"模型 {model} 已装进浏览器（{state.get('load_s')} 秒）", flush=True)
                return chrome, server, ws
            time.sleep(1.5)
        raise SystemExit("模型装进浏览器超时")
    except BaseException:
        chrome.kill()
        server.shutdown()
        raise


def stop_browser(chrome, server) -> None:
    chrome.terminate()
    try:
        chrome.wait(timeout=10)
    except subprocess.TimeoutExpired:
        chrome.kill()
    server.shutdown()


def batches_of(rows: list[LiveSentence]) -> list[list[LiveSentence]]:
    batches, current, chars = [], [], 0
    for row in rows:
        current.append(row)
        chars += len(row.raw)
        if chars >= MIN_CHARS_FOR_BRAIN:
            batches.append(current)
            current, chars = [], 0
    if current:
        batches.append(current)
    return batches


def sizes() -> None:
    """不跑模型，只看每批材料（系统提示 + 用户材料）在砍之前、砍之后各有多少字。"""
    course = load_course(DATA.parent, "cds701-lec3")
    rows = sentences_from_replay()
    with tempfile.TemporaryDirectory() as d:
        session = LiveSession("eval", course, SETTINGS, Path(d))
        session.running = False
        for thread in session.threads[1:]:
            thread.join(timeout=5)
        stats = {"full": [], "compact": []}
        parts: dict[str, int] = {}
        for batch in batches_of(rows):
            ctx = session._context(batch)
            if not parts:
                visible = {k: v for k, v in ctx.items() if k not in ("known_nodes", "known_terms", "titles")}
                parts = {k: len(json.dumps(v, ensure_ascii=False)) for k, v in visible.items()}
            for name, c in (("full", ctx), ("compact", compact_context(ctx))):
                visible = {k: v for k, v in c.items() if k not in ("known_nodes", "known_terms", "titles")}
                stats[name].append(len(json.dumps(visible, ensure_ascii=False)))
        print(f"完整版系统提示 {len(SYSTEM_PROMPT)} 字；精简版 {len(COMPACT_SYSTEM_PROMPT)} 字")
        print("第一批材料各部分字数：", "，".join(f"{k} {v}" for k, v in sorted(parts.items(), key=lambda x: -x[1])))
        for name, values in stats.items():
            print(f"{name}: 每批 {sum(values) / len(values):.0f} 字（最长 {max(values)}，最短 {min(values)}），"
                  f"超过 {BUDGET_CHARS} 字的有 {sum(v > BUDGET_CHARS for v in values)}/{len(values)} 批")
        session.stop()


def main() -> None:
    course = load_course(DATA.parent, "cds701-lec3")
    rows = sentences_from_replay()
    replay = load_replay(DATA.parent, "cds701-lec3")
    reference, extra_parents = replay["segments"], {n["id"]: n["parent"] for n in replay["extra_nodes"]}
    chrome = server = ws = None
    with tempfile.TemporaryDirectory() as d:
        session = LiveSession("eval", course, SETTINGS, Path(d))
        session.running = False
        for thread in session.threads[1:]:
            thread.join(timeout=5)
        chrome, server, ws = start_browser(MODEL)
        session.brain = WebBrain(ws)
        title = {nid: n["title"] for nid, n in course.nodes.items()}
        results, failures, retries, too_long = [], 0, 0, 0
        try:
            for batch in batches_of(rows):
                ctx = compact_context(session._context(batch))
                if len(json.dumps({k: v for k, v in ctx.items() if k not in ("known_nodes", "known_terms", "titles")},
                                  ensure_ascii=False)) > BUDGET_CHARS:
                    too_long += 1
                    print(f"\n句 {batch[0].idx}–{batch[-1].idx}  材料太长，放不进 4096 tokens，跳过")
                    continue
                t0 = time.time()
                entry, stats = session.brain.think(ctx)
                used = round((time.time() - t0) * 1000)
                span = f"句 {batch[0].idx}–{batch[-1].idx}"
                if entry is None:
                    failures += 1
                    print(f"\n{span}  失败（{used / 1000:.1f} 秒）：{stats.get('error', '')[:120]}")
                    continue
                retries += stats.get("attempts", 1) > 1
                before = set(session.nodes)
                session._apply(entry, batch, used, stats)
                added = [n for n in session.nodes if n not in before]
                at = entry["at"]
                print(f"\n{span}  {used / 1000:.1f} 秒" + (f"（第一次不合格：{stats.get('error', '')[:150]}）" if stats.get("attempts", 1) > 1 else "")
                      + f"  [读 {stats.get('read_tokens', 0)}，写 {stats.get('write_tokens', 0)} tokens]")
                print(f"  大脑认为属于：{chapter_name(entry, title, all_parents(extra_parents))}  →  高亮「{title.get(at, at)}」")
                for nid in added:
                    n = session.nodes[nid]
                    print(f"  新增：「{n['title']}」 挂在「{title.get(n['parent'], n['parent'])}」下")
                print(f"  讲解点：{entry['point']}")
                verdict, chapter_ok, hand_ats = "", None, []
                if reference:
                    hand = [seg["instruction"] for seg in reference if seg["s"][0] <= batch[-1].idx and seg["s"][1] >= batch[0].idx]
                    hand_ats = [i["at"] for i in hand]
                    parents = all_parents(extra_parents)
                    relation = relation_to_reference(at, hand_ats, title, extra_parents)
                    chapter_ok = any(chapter_of(at, parents) == chapter_of(h, parents) for h in hand_ats)
                    names = "」「".join(title.get(a, a) for a in dict.fromkeys(hand_ats))
                    label = {"same": "一致", "around": "位置对（上下级）", "diff": "不一致"}[relation]
                    print(f"  手写参照：高亮「{names}」 → {label}；一级章节{'归对' if chapter_ok else '归错'}")
                    verdict = relation
                results.append({"span": span, "at": at, "title": title.get(at, at), "added": [session.nodes[n]["title"] for n in added],
                                "chapter_ok": chapter_ok, "ms": used, "verdict": verdict, "point": entry["point"],
                                "hand": list(dict.fromkeys(hand_ats)), "tokens": (stats.get("read_tokens", 0), stats.get("write_tokens", 0))})
        finally:
            stop_browser(chrome, server)

        print("\n========== 汇总 ==========")
        print(f"大脑：浏览器里的 {MODEL}（材料经过 compact，上限 {BUDGET_CHARS} 字）")
        print(f"大脑调用 {len(results) + failures} 次：成功 {len(results)}，失败 {failures}，重试后成功 {retries}；材料太长跳过 {too_long} 批")
        if results:
            ms = [r["ms"] for r in results]
            read = sum(r["tokens"][0] for r in results)
            write = sum(r["tokens"][1] for r in results)
            print(f"每次耗时：平均 {sum(ms) / len(ms) / 1000:.1f} 秒，最慢 {max(ms) / 1000:.1f} 秒")
            print(f"高亮了 {len({r['at'] for r in results})} 个不同节点；新增节点共 {sum(len(r['added']) for r in results)} 个")
            if read:
                print(f"用量：读 {read} + 写 {write} tokens，平均每次读 {read // len(results)}、写 {write // len(results)}")
            same = sum(1 for r in results if r["verdict"] == "same")
            around = sum(1 for r in results if r["verdict"] == "around")
            chap = sum(1 for r in results if r["chapter_ok"])
            print(f"一级章节归对：{chap}/{len(results)}")
            print(f"和手写参照对照：一致 {same}，位置对但粗细不同 {around}，归错 {len(results) - same - around}（共 {len(results)} 段）")
        if OUT:
            try:
                Path(OUT).write_text(json.dumps({"model": MODEL, "engine": "web", "results": results, "failures": failures,
                                                 "too_long": too_long}, ensure_ascii=False, indent=1), encoding="utf-8")
            except OSError as exc:
                print(f"（结果文件没写成：{exc.__class__.__name__}）")
        session.stop()


if __name__ == "__main__":
    sizes() if "--sizes" in sys.argv else main()
