"""本地服务：提供页面和数据接口。

HTTP 部分只用 Python 标准库；语音识别引擎需要工程虚拟环境里的 faster-whisper，
run.py 会自动切换到虚拟环境的解释器。

接口：
    GET  /?course=<课程 id>&mode=replay|live   课堂页面
    GET  /api/course?id=<课程 id>               课程包
    GET  /api/courses                           所有课程清单
    POST /api/course/upload                     上传 PDF/PPTX/DOCX 生成课程包（multipart：file、teacher）
    GET  /api/course/status?id=<课程 id>        这个课程包是否还在后台补充
    GET  /api/replay?id=<课程 id>               回放计划
    GET  /slides/<课程 id>/pNN.png              课件缩略图
    POST /api/marks                             保存课堂标记
    GET  /api/settings                          设置、电脑自检、引擎状态
    POST /api/settings                          保存设置
    POST /api/asr/test                          上传一段 16k PCM，试识别
    POST /api/brain/test                        试一次大脑
    POST /api/live/start                        开始上课
    POST /api/live/stop                         结束上课
    POST /api/live/audio                        上传一块 16k 单声道 16 位 PCM
    GET  /api/live/state?since=<n>              实时会话状态和事件
    GET  /api/live/events?since=<n>             事件推送（SSE）
"""
import json
import mimetypes
import queue
import re
import sys
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
DATA_DIR = ROOT / "data"

_courses: dict[str, dict] = {}
_replays: dict[str, dict] = {}
_settings = None            # app.settings.Settings
_engine = None              # 当前识别引擎实例
_engine_key: tuple = ()
_engine_lock = threading.Lock()
_hardware: dict = {"at": 0.0, "data": None}
LIVE: dict = {"session": None}
BUILDING: dict[str, dict] = {}   # 正在后台补充的课程包


from app.settings import public as public_settings  # noqa: E402


def get_settings():
    global _settings
    if _settings is None:
        from app.settings import Settings
        _settings = Settings(DATA_DIR)
    return _settings


def ensure_engine(block: bool = False):
    """按当前设置准备识别引擎，必要时在后台加载模型。block=True 时等它加载完。"""
    global _engine, _engine_key
    cfg = get_settings().data["asr"]
    key = (cfg["engine"], cfg["model"], cfg["device"])
    with _engine_lock:
        if _engine is None or _engine_key != key:
            from app.asr import make_engine
            _engine = make_engine(*key)
            _engine_key = key
            threading.Thread(target=_engine.load, name="load-engine", daemon=True).start()
        engine = _engine
    if block:
        deadline = time.time() + 180
        while not engine.ready and engine.error is None and time.time() < deadline:
            time.sleep(0.2)
    return engine


def hardware_check() -> dict:
    """电脑自检结果缓存 30 秒（system_profiler 要一两秒）。"""
    if _hardware["data"] is None or time.time() - _hardware["at"] > 30:
        from app.selfcheck import check
        _hardware["data"], _hardware["at"] = check(str(ROOT)), time.time()
    return _hardware["data"]


def engine_status() -> dict:
    engine = ensure_engine()
    cfg = get_settings().data["asr"]
    loading = not engine.ready and not engine.error
    return {"engine": cfg["engine"], "model": cfg["model"], "device": cfg["device"],
            "ready": engine.ready, "loading": loading, "error": engine.error,
            "load_seconds": engine.load_seconds}


def _enrich_later(course_id: str, out_dir: Path) -> None:
    """上传后的后台任务：用大脑补术语表和每页关键词，写回课程包，让页面刷新。"""
    from app import course_builder as cb

    path = out_dir / "course_package.json"
    try:
        package = json.loads(path.read_text(encoding="utf-8"))
        stop = lambda: BUILDING[course_id].get("cancel")  # 上课开始后把机器让给实时识别
        BUILDING[course_id]["stage"] = "terms"
        cb.enrich_glossary(package, current_brain(), stop=stop)
        BUILDING[course_id]["stage"] = "keywords"
        cb.enrich_keywords(package, current_brain(), stop=stop)
        path.write_text(json.dumps(package, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as exc:  # 补充失败不影响规则版
        BUILDING[course_id].setdefault("errors", 0)
        BUILDING[course_id]["errors"] += 1
        print(f"课程包补充失败 {course_id}: {exc}", file=sys.stderr)
    finally:
        _courses.pop(course_id, None)
        _replays.pop(course_id, None)
        BUILDING.pop(course_id, None)


def current_brain():
    from app.brain import make_brain
    cfg = get_settings().data["brain"]
    return make_brain(cfg["engine"], cfg["url"], cfg["model"], cfg.get("key", ""))


def brain_status() -> dict:
    from app.brain import CLOUD_PRESETS
    cfg = get_settings().data["brain"]
    brain = current_brain()
    if cfg["engine"] == "cloud":
        ok, message = brain.ping()
        models = brain.models() if ok else []  # 密钥不对时不去读列表，免得多报一次错
    else:
        models = brain.models() if hasattr(brain, "models") else []
        ok, message = brain.ping()
    return {"engine": cfg["engine"], "ok": ok, "message": message, "models": models,
            "model": cfg["model"] or (models[0] if models else ""), "presets": CLOUD_PRESETS}


def _safe_child(base: Path, rel: str) -> Path | None:
    """只允许访问 base 目录里面的文件。"""
    target = (base / rel).resolve()
    if target == base or base not in target.parents:
        return None
    return target


class Handler(BaseHTTPRequestHandler):
    server_version = "LectureMap/0.2"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 页面上每次取图、送音频都会打日志，太吵，关掉
        pass

    def _send(self, status: int, body: bytes, ctype: str, cache: str = "no-store") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_json(self, obj, status: int = 200) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _body(self, limit: int = 4_000_000) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        if length > limit:
            raise ValueError("请求体太大")
        return self.rfile.read(length) if length else b""

    def _json_body(self) -> dict:
        raw = getattr(self, "raw_body", None)
        if raw is None:
            raw = self._body()
        data = json.loads(raw) if raw else {}
        if not isinstance(data, dict):
            raise ValueError("请求体应为 JSON 对象")
        return data

    # ---------- GET ----------
    def do_GET(self) -> None:
        url = urlparse(self.path)
        query = parse_qs(url.query)
        course_id = (query.get("id") or query.get("course") or [""])[0]
        try:
            if url.path in ("/api/course", "/api/replay"):
                self._course_or_replay(url.path, course_id)
            elif url.path == "/api/settings":
                self._send_json({"settings": public_settings(get_settings().data), "hardware": hardware_check(),
                                 "asr": engine_status(), "brain": brain_status()})
            elif url.path == "/api/courses":
                self._courses()
            elif url.path == "/api/course/status":
                course_id = (query.get("id") or [""])[0]
                self._send_json({"enriching": course_id in BUILDING, "stage": (BUILDING.get(course_id) or {}).get("stage", "")})
            elif url.path == "/api/live/state":
                self._live_state(int((query.get("since") or ["0"])[0]))
            elif url.path == "/api/live/events":
                self._live_events(int((query.get("since") or ["0"])[0]))
            elif url.path == "/api/marks":
                self._load_marks(course_id, (query.get("session") or [""])[0])
            else:
                self._static(url, course_id)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # 接口出错时给页面一个能看懂的提示
            if not self.wfile.closed:
                try:
                    self._send_json({"error": f"{type(exc).__name__}: {exc}"[:300]}, 500)
                except OSError:
                    pass

    def _courses(self) -> None:
        """data 下所有课程包的清单，给页面的“换课件”用。"""
        items = []
        for folder in sorted(p for p in DATA_DIR.iterdir() if p.is_dir()):
            pkg = folder / "course_package.json"
            if not pkg.exists():
                continue
            try:
                data = json.loads(pkg.read_text(encoding="utf-8"))
            except ValueError:
                continue
            items.append({"id": folder.name, "title": data.get("title", folder.name), "teacher": data.get("teacher", ""),
                          "slides": data.get("slide_count", 0), "nodes": len(data.get("outline", [])),
                          "has_replay": (folder / "brain_script.json").exists()})
        self._send_json({"courses": items})

    def _multipart(self) -> dict[str, tuple[str, bytes]]:
        """解析 multipart/form-data。返回 {字段名: (文件名或"", 内容)}。"""
        ctype = self.headers.get("Content-Type", "")
        m = re.search(r'boundary="?([^";]+)"?', ctype)
        if not m or not ctype.startswith("multipart/form-data"):
            raise ValueError("上传要用 multipart/form-data")
        boundary = ("--" + m.group(1)).encode("utf-8")
        out: dict[str, tuple[str, bytes]] = {}
        for part in self.raw_body.split(boundary):
            part = part.strip(b"\r\n")
            if not part or part == b"--" or b"\r\n\r\n" not in part:
                continue
            head, _, body = part.partition(b"\r\n\r\n")
            name = re.search(r'name="([^"]*)"', head.decode("utf-8", "replace"))
            filename = re.search(r'filename="([^"]*)"', head.decode("utf-8", "replace"))
            if name:
                out[name.group(1)] = (filename.group(1) if filename else "", body.rstrip(b"\r\n"))
        return out

    def _course_upload(self) -> None:
        import hashlib
        from app import course_builder as cb

        if LIVE["session"] is not None and LIVE["session"].running:
            self._send_json({"ok": False, "error": "上课过程中不能换课件，请先结束上课"}, 409)
            return
        fields = self._multipart()
        if "file" not in fields:
            raise ValueError("没有收到文件")
        filename, content = fields["file"]
        if not filename or not content:
            raise ValueError("没有收到文件")
        suffix = Path(filename).suffix.lower()
        if suffix not in (".pdf", ".pptx", ".docx"):
            raise ValueError("只支持 PDF、PPTX、Word（.docx）")
        if len(content) > 80 * 1024 * 1024:
            raise ValueError("文件超过 80MB")
        teacher = fields.get("teacher", ("", b""))[1].decode("utf-8", "replace").strip()[:40]
        stem = hashlib.md5(content).hexdigest()[:12]
        tmp = DATA_DIR / "uploads"
        tmp.mkdir(parents=True, exist_ok=True)
        temp = tmp / f"{stem}{suffix}"
        temp.write_bytes(content)
        try:
            deck = cb.extract(temp)
            package, warnings = cb.build_package(deck, filename, teacher, "zh" if get_settings().data["language"] == "yue" else get_settings().data["language"])
            out = cb.save_package(package, DATA_DIR)
            (out / ("source" + suffix)).write_bytes(content)
            deck.source = out / ("source" + suffix)
            cb.render_cards(deck, out / "slides")
            _courses.pop(package["id"], None)
            _replays.pop(package["id"], None)
            cfg = get_settings().data["brain"]
            enriching = False
            if cfg["engine"] != "none":
                ok, _ = current_brain().ping()
                if ok:
                    # 大脑补充要一两分钟，放在后台做，页面先拿到规则版，好了会自动刷新
                    BUILDING[package["id"]] = {"stage": "starting", "errors": 0}
                    threading.Thread(target=_enrich_later, args=(package["id"], out), daemon=True).start()
                    enriching = True
                    warnings.append("大纲和关键词已按规则生成；大脑正在后台补充术语解释、容易听错的写法和每页的关键词，本地模型要几分钟，完成后自动更新。")
                else:
                    warnings.append("大脑没有连上，术语表和每页关键词只有规则抽出的版本。可以在课前检查里连上大脑后重新上传。")
            from app.course import load_course
            course = load_course(DATA_DIR, package["id"])
            self._send_json({"ok": True, "course": course.public(), "warnings": warnings,
                             "enriching": enriching})
        finally:
            temp.unlink(missing_ok=True)

    def _course_or_replay(self, path: str, course_id: str) -> None:
        if not course_id or not (DATA_DIR / course_id).is_dir():
            self._send_json({"error": f"没有这个课程：{course_id!r}"}, 404)
            return
        if path == "/api/course":
            if course_id not in _courses:
                from app.course import load_course
                _courses[course_id] = load_course(DATA_DIR, course_id).public()
            self._send_json(_courses[course_id])
        else:
            if not all((DATA_DIR / course_id / f).exists() for f in ("transcript_full.txt", "brain_script.json")):
                self._send_json({"error": "这门课没有回放"}, 404)
                return
            if course_id not in _replays:
                from app.replay import load_replay
                _replays[course_id] = load_replay(DATA_DIR, course_id)
            self._send_json(_replays[course_id])

    def _static(self, url, course_id: str) -> None:
        parts = [p for p in url.path.split("/") if p]
        if len(parts) == 3 and parts[0] == "slides":
            target = _safe_child(DATA_DIR / parts[1] / "slides", parts[2])
            self._send_file(target)
            return
        if len(parts) >= 2 and parts[0] == "web-models":
            # 浏览器里的模型文件（课前用 tools/fetch_web_model.py 下好）。文件名固定不再变，让浏览器放心缓存。
            target = _safe_child(DATA_DIR / "web-models", "/".join(parts[1:]))
            if target is not None and target.is_file():
                ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                self._send(200, target.read_bytes(), ctype, "public, max-age=31536000, immutable")
            else:
                self._send(404, "没有这个文件".encode("utf-8"), "text/plain; charset=utf-8")
            return
        rel = "index.html" if url.path in ("/", "") else url.path.lstrip("/")
        self._send_file(_safe_child(WEB_DIR, rel))

    def _send_file(self, target: Path | None) -> None:
        if target is None or not target.is_file():
            self._send(404, "没有这个文件".encode("utf-8"), "text/plain; charset=utf-8")
            return
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype == "application/javascript":
            ctype += "; charset=utf-8"
        self._send(200, target.read_bytes(), ctype)

    def _live_state(self, since: int) -> None:
        session = LIVE["session"]
        if session is None:
            self._send_json({"running": False, "events": []})
            return
        with session.lock:
            self._send_json({"running": session.running, **session.snapshot(),
                             "events": session.events[since:]})

    def _live_events(self, since: int) -> None:
        session = LIVE["session"]
        if session is None:
            self._send_json({"error": "还没有开始上课"}, 404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        backlog, q = session.subscribe(since)
        try:
            for event in backlog + [None]:
                if event is not None:
                    self._sse_write(event)
            while True:
                try:
                    event = q.get(timeout=15)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                self._sse_write(event)
                if event["type"] == "end":
                    break
        finally:
            session.unsubscribe(q)

    def _sse_write(self, event: dict) -> None:
        self.wfile.write(f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode("utf-8"))
        self.wfile.flush()

    # ---------- POST ----------
    def do_POST(self) -> None:
        url = urlparse(self.path)
        try:
            # 先把请求体读完再处理。浏览器会复用连接，残留在连接里的请求体
            # 会被当成下一个请求的开头，后面所有请求都会出错。
            self.raw_body = self._body(limit=85 * 1024 * 1024 if url.path == "/api/course/upload" else 16000 * 2 * 31)
        except ValueError as exc:
            self.close_connection = True
            self._send_json({"ok": False, "error": str(exc)}, 413)
            return
        try:
            if url.path == "/api/marks":
                self._save_marks()
            elif url.path == "/api/settings":
                self._save_settings()
            elif url.path == "/api/asr/test":
                self._asr_test()
            elif url.path == "/api/brain/test":
                self._brain_test()
            elif url.path == "/api/live/start":
                self._live_start()
            elif url.path == "/api/course/upload":
                self._course_upload()
            elif url.path == "/api/live/stop":
                self._live_stop()
            elif url.path == "/api/live/audio":
                self._live_audio()
            else:
                self._send(404, b"", "text/plain")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (ValueError, json.JSONDecodeError) as exc:
            self._send_json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:
            self._send_json({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}, 500)

    def _marks_file(self, course_id: str, session_id: str) -> Path | None:
        if not course_id or "/" in course_id or ".." in course_id:
            return None
        session_id = "".join(ch for ch in session_id if ch.isalnum() or ch in "-_")[:64] or "replay"
        return DATA_DIR / course_id / "sessions" / f"marks-{session_id}.json"

    def _load_marks(self, course_id: str, session_id: str) -> None:
        target = self._marks_file(course_id, session_id)
        if target is None or not target.is_file():
            self._send_json({"marks": []})
            return
        try:
            marks = json.loads(target.read_text(encoding="utf-8"))
        except ValueError:
            marks = []
        self._send_json({"marks": marks if isinstance(marks, list) else []})

    def _save_marks(self) -> None:
        payload = self._json_body()
        course_id = str(payload.get("course", ""))
        marks = payload.get("marks")
        if not isinstance(marks, list) or len(json.dumps(marks, ensure_ascii=False)) > 200_000:
            raise ValueError("标记数据不合法")
        target = self._marks_file(course_id, str(payload.get("session") or "replay"))
        if target is None:
            raise ValueError("课程 id 不合法")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(marks, ensure_ascii=False, indent=1), encoding="utf-8")
        self._send_json({"ok": True, "saved": str(target.relative_to(ROOT))})

    def _save_settings(self) -> None:
        if LIVE["session"] is not None and LIVE["session"].running:
            self._send_json({"ok": False, "error": "上课过程中不能改设置，请先结束上课"}, 409)
            return
        patch = self._json_body()
        data = get_settings().save(patch)
        ensure_engine()
        self._send_json({"ok": True, "settings": public_settings(data)})

    def _asr_test(self) -> None:
        import numpy as np
        from app.asr import SR, pcm_bytes_to_float
        pcm = self.raw_body  # 最多 30 秒
        if len(pcm) < 1600:
            raise ValueError("录音太短，至少录 0.1 秒")
        engine = ensure_engine(block=True)
        if engine.error or not engine.ready:
            raise RuntimeError(engine.error or "识别模型没有加载成功")
        course_id = (parse_qs(urlparse(self.headers.get("Referer", "")).query).get("course") or [""])[0]
        prompt = ""
        if course_id and (DATA_DIR / course_id).is_dir():
            from app.course import load_course
            course = load_course(DATA_DIR, course_id)
            names = [(t.get("en") if t.get("en") and len(t.get("en", "")) <= 24 else t["zh"]) for t in list(course.terms.values())[:40]]
            prompt = "以下是大学课堂的普通话讲解，会夹杂英文术语，例如：" + "、".join(dict.fromkeys(names))[:220]
        samples = pcm_bytes_to_float(pcm)
        t0 = time.time()
        found = engine.transcribe(samples, get_settings().data["language"], prompt)
        self._send_json({"ok": True, "text": "".join(s["text"] for s in found),
                         "seconds": round(len(samples) / SR, 1),
                         "ms": round((time.time() - t0) * 1000)})

    def _brain_test(self) -> None:
        course_id = (parse_qs(urlparse(self.headers.get("Referer", "")).query).get("course") or [""])[0]
        course = None
        if course_id and (DATA_DIR / course_id).is_dir():
            from app.course import load_course
            course = load_course(DATA_DIR, course_id)
        cfg = get_settings().data["brain"]
        brain = current_brain()
        if course is None:
            self._send_json({"ok": False, "error": "请先在页面上选一门课再测试大脑"})
            return
        # 和上课时完全一样的材料组装方式，这样测出来的才是上课时的表现
        from app.live import build_context
        nodes = {nid: {"title": n["title"], "parent": n.get("parent"), "source": "slide",
                       "pages": n.get("pages"), "status": "upcoming", "explain": n.get("explain", "")}
                 for nid, n in course.nodes.items()}
        context = build_context(
            course, nodes, None, [], [], None, [],
            [{"n": 0, "text": "这个还是讲分类的这个流程。第一步给他这个数据表，有特征有标签，然后都给模型去做训练。"}],
        )
        t0 = time.time()
        entry, stats = brain.think(context)
        self._send_json({"ok": entry is not None, "ms": round((time.time() - t0) * 1000),
                         "error": stats.get("error", ""), "instruction": entry,
                         "timing": {k: stats.get(k, 0) for k in ("read_tokens", "read_ms", "write_tokens", "write_ms", "load_ms")}})

    def _live_start(self) -> None:
        from app.course import load_course
        payload = self._json_body()
        course_id = str(payload.get("course", ""))
        if not course_id or "/" in course_id or ".." in course_id or not (DATA_DIR / course_id).is_dir():
            raise ValueError("课程 id 不合法")
        if LIVE["session"] is not None and LIVE["session"].running:
            self._send_json({"ok": False, "error": "已经在上课了"}, 409)
            return
        from app.live import LiveSession
        ensure_engine(block=True)
        engine = ensure_engine()
        if engine.error or not engine.ready:
            raise RuntimeError(engine.error or "识别模型没有加载成功")
        for job in BUILDING.values():  # 上课要紧：后台补充先停，剩下的下次再补
            job["cancel"] = True
        session_id = datetime.now().strftime("live-%Y%m%d-%H%M%S")
        out_dir = DATA_DIR / course_id / "sessions" / session_id
        LIVE["session"] = LiveSession(session_id, load_course(DATA_DIR, course_id), get_settings().data, out_dir)
        with LIVE["session"].lock:
            self._send_json({"ok": True, **LIVE["session"].snapshot(), "events": list(LIVE["session"].events)})

    def _live_stop(self) -> None:
        session = LIVE["session"]
        if session is None:
            self._send_json({"ok": False, "error": "现在没有在上课"}, 409)
            return
        self._send_json({"ok": True, **session.stop()})

    def _live_audio(self) -> None:
        session = LIVE["session"]
        if session is None or not session.running:
            self._send_json({"ok": False, "error": "现在没有在上课"}, 409)
            return
        pcm = self.raw_body  # 一块最多 5 秒
        if len(pcm) > 16000 * 2 * 5 + 2:
            raise ValueError("音频块太大，一块最多 5 秒")
        if len(pcm) % 2:
            raise ValueError("音频数据长度应为偶数")
        session.feed_audio(pcm)
        self._send_json({"ok": True})


class LectureServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address) -> None:
        # 浏览器关页面、刷新时会直接断开连接，这是正常现象，不用打堆栈
        import sys
        if isinstance(sys.exc_info()[1], (ConnectionResetError, BrokenPipeError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def serve(port: int = 8765, open_browser: bool = True, course_id: str = "cds701-lec3") -> None:
    httpd = LectureServer(("127.0.0.1", port), Handler)  # 只监听本机
    url = f"http://localhost:{port}/?course={course_id}"
    print(f"课堂实时导图已启动：{url}\n按 Ctrl+C 结束。")
    threading.Thread(target=ensure_engine, name="preload-engine", daemon=True).start()
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已结束。")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    serve(int(args[0]) if args and args[0].isdigit() else 8765)
