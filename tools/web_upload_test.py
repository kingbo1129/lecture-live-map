"""网页版上传课件：在真实浏览器里把 PDF / PPTX / DOCX 变成课程包，并走一遍“选择文件 → 上传并打开”的界面流程。

用法：
    .venv/bin/python tools/web_upload_test.py [课件文件 …]
不带参数时用测试里造的 PDF 和 Word，再加 ~/Desktop/DAIS博士 里的课件 PDF 和一份 Word。

PPTX、DOCX 的抽取两边逻辑相同，课程包应当和 Python 版完全一致；
PDF 的文字由 pdf.js 读，和 PyMuPDF 逐行取法不同，只要求章节数、页数和章名一致，并列出术语的重合情况。

测试用的 PDF 有两份：一份不嵌入字体（PyMuPDF 自带中文字体），pdf.js 读不到这种文件的正文，只检查能给出提示；
一份嵌入字体（和 PowerPoint、Word 导出的一样），没有可用的中文字体文件时跳过。
"""
import json
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from urllib.parse import unquote
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import course_builder as cb  # noqa: E402
from tests.test_course_builder import make_docx, make_pdf  # noqa: E402
from tools.browser_live_test import WS  # noqa: E402
from tools.js_course_parity import same  # noqa: E402
from tools.web_mode_test import CHROME, WEB, Handler  # noqa: E402

DEBUG_PORT = 9467
PROFILE = Path("/tmp/lecture-audio/chrome-web-upload")


class UploadHandler(Handler):
    """在静态文件服务上加一个 /fixtures/ 目录：测试用的课件放在这里，页面用 fetch 取。"""

    fixtures: Path = Path("/nonexistent")

    def do_GET(self):
        path = self.path.split("?")[0]
        if path.startswith("/fixtures/"):
            target = (self.fixtures / unquote(path[len("/fixtures/"):])).resolve()
            if not str(target).startswith(str(self.fixtures)) or not target.is_file():
                self.send_response(404); self.end_headers(); return
            body = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()


def outline_titles(nodes, depth=0):
    out = []
    for n in nodes:
        out.append("  " * depth + n["title"])
        out += outline_titles(n.get("children", []), depth + 1)
    return out


def main() -> None:
    files = [Path(x) for x in sys.argv[1:] if x != "--dump"]   # --dump：把两边每一页的标题和正文行写到 /tmp/lecture-upload-*-<文件名>.json，方便对比
    if not files:
        d = Path(tempfile.mkdtemp(prefix="lecture-upload-"))
        make_pdf(d / "lec_no_font.pdf")
        make_docx(d / "book.docx")
        files = [d / "lec_no_font.pdf", d / "book.docx"]
        cjk_font = next((f for f in (
            "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",   # macOS
            "C:/Windows/Fonts/msyh.ttc",                              # Windows 微软雅黑
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",  # Linux
        ) if Path(f).is_file()), None)
        if cjk_font:
            make_pdf(d / "lec.pdf", fontfile=cjk_font)
            files.insert(0, d / "lec.pdf")
        else:
            print("提示  这台电脑上没找到可用的中文字体文件，跳过“嵌入字体的 PDF”这一项")
        intro = Path.home() / "Desktop" / "DAIS博士" / "1_Course_Introduction.pdf"
        notes = Path.home() / "Desktop" / "DAIS博士" / "课件老师讲的内容.docx"
        for src in (intro, notes):   # 真实课件复制到临时目录里，测试过程中原文件不会被改动
            if src.is_file():
                (d / src.name).write_bytes(src.read_bytes())
                files.append(d / src.name)
    UploadHandler.fixtures = files[0].parent.resolve()
    for f in files[1:]:
        if f.resolve().parent != files[0].parent.resolve():
            raise SystemExit("请把测试用的课件放在同一个目录里")

    import http.server
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), UploadHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    chrome = subprocess.Popen([
        CHROME, "--headless=new", "--no-sandbox", "--disable-gpu", "--in-process-gpu",
        "--no-first-run", "--no-default-browser-check", f"--remote-debugging-port={DEBUG_PORT}", "--remote-allow-origins=*",
        f"--user-data-dir={PROFILE}", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    bad = []

    def check(name, ok, detail=""):
        print(("通过  " if ok else "失败  ") + name + (f"  ({detail})" if detail else ""))
        if not ok:
            bad.append(name)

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
        n = [0]

        def ev(expr, await_promise=True):
            n[0] += 1
            r = ws.call(n[0], "Runtime.evaluate", {"expression": expr, "awaitPromise": await_promise, "returnByValue": True})
            if "exceptionDetails" in r:
                return "异常：" + json.dumps(r["exceptionDetails"].get("exception", {}).get("description", ""))[:400]
            return r.get("result", {}).get("value")

        ws.call(1, "Page.navigate", {"url": f"{base}/?course=nope&selftest=web"})
        for _ in range(60):
            time.sleep(0.5)
            if ev("typeof window.__lecture !== 'undefined'", False) is True:
                break
        check("页面加载（没有本地助手）", ev("typeof window.__lecture !== 'undefined'", False) is True)

        for f in files:
            t0 = time.time()
            raw = ev(f"""(async () => {{
              const web = await import("/core/web-mode.js");
              const bytes = new Uint8Array(await (await fetch("/fixtures/{f.name}")).arrayBuffer());
              try {{
                const r = await web.addCourseFromFile(new File([bytes], {json.dumps(f.name)}));
                return JSON.stringify({{pkg: r.pkg, warnings: r.warnings}});
              }} catch (e) {{ return JSON.stringify({{error: String(e && e.message || e)}}); }}
            }})()""")
            secs = time.time() - t0
            if not isinstance(raw, str) or raw.startswith("异常") or raw is None:
                check(f"生成课程包：{f.name}", False, str(raw)[:300])
                continue
            got = json.loads(raw)
            if "error" in got:
                check(f"生成课程包：{f.name}", False, got["error"][:300])
                continue
            pkg = got["pkg"]
            deck = cb.extract(f)
            py_pkg, _ = cb.build_package(deck, f.name)
            tops_py, tops_js = outline_titles(py_pkg["outline"]), outline_titles(pkg["outline"])
            same_outline = tops_py == tops_js
            check(f"生成课程包：{f.name}", pkg["slide_count"] == py_pkg["slide_count"] and bool(pkg["outline"]),
                  f"{pkg['slide_count']} 页、{len(pkg['outline'])} 个一级章节、{len(pkg['glossary'])} 条术语，{secs:.1f} 秒")
            if f.suffix.lower() == ".pdf" and f.name == "lec_no_font.pdf":
                warned = any("没有嵌入字体" in w for w in got["warnings"])
                check("不嵌入字体的 PDF：读不到正文时给出提示", warned and pkg["slide_count"] == py_pkg["slide_count"],
                      f"页数 {pkg['slide_count']}，提示 {len(got['warnings'])} 条")
                continue
            if f.suffix.lower() == ".pdf":
                check(f"PDF 的章节和页数与本地助手版一致：{f.name}", same_outline and pkg["slide_count"] == py_pkg["slide_count"],
                      "" if same_outline else f"浏览器 {len(tops_js)} 个节点，本地助手 {len(tops_py)} 个节点")
                if got["warnings"]:
                    print("      提示：" + "；".join(got["warnings"]))
                a = {t["en"] or t["zh"] for t in py_pkg["glossary"]}
                b = {t["en"] or t["zh"] for t in pkg["glossary"]}
                print(f"      术语重合 {len(a & b)} / {len(a)}（本地助手版）")
                if "--dump" in sys.argv:
                    # 两边每一页的标题和正文行，方便逐页对比
                    Path(f"/tmp/lecture-upload-py-{f.stem}.json").write_text(json.dumps(
                        {"outline": py_pkg["outline"], "pages": [{"n": p.n, "title": p.title, "lines": p.lines} for p in deck.pages]}, ensure_ascii=False, indent=1))
                    deck_js = json.loads(ev(f"""(async () => {{
                      const cb = await import("/core/course_builder.js");
                      const bytes = new Uint8Array(await (await fetch("/fixtures/{f.name}")).arrayBuffer());
                      const deck = await cb.extractPdf(bytes, {json.dumps(f.name)});
                      return JSON.stringify(deck.pages);
                    }})()"""))
                    Path(f"/tmp/lecture-upload-js-{f.stem}.json").write_text(json.dumps({"outline": pkg["outline"], "pages": deck_js}, ensure_ascii=False, indent=1))
            else:
                diffs = same(py_pkg, pkg)
                check(f"课程包与本地助手版完全一致：{f.name}", not diffs, "" if not diffs else diffs[0][:200])

        # 界面流程：选文件 → “上传并打开” → 跳到这门课
        f = files[0]
        ev("localStorage.removeItem('lecture-web-courses'); window.__lecture.openPicker(); true")
        time.sleep(0.8)
        check("选择课件面板里可以直接选 PDF / PPTX / Word",
              ev("""(() => {{ const i = document.querySelector("#pkg-file"); return !document.querySelector("#picker-upload-web").hidden
                && ["pdf", "pptx", "docx", "json"].every((x) => i.accept.includes("." + x)); }})()""", False) is True)
        raw = ev(f"""(async () => {{
          const bytes = new Uint8Array(await (await fetch("/fixtures/{f.name}")).arrayBuffer());
          const input = document.querySelector("#pkg-file");
          const dt = new DataTransfer(); dt.items.add(new File([bytes], {json.dumps(f.name)}));
          input.files = dt.files;
          document.querySelector("#pkg-open").click();
          const t0 = Date.now();
          while (Date.now() - t0 < 120000) {{
            await new Promise((r) => setTimeout(r, 300));
            const text = document.querySelector("#pkg-status").textContent;
            if (text.includes("已生成") || text.includes("没能读入")) return JSON.stringify({{status: text}});
          }}
          return JSON.stringify({{status: "超时：" + document.querySelector("#pkg-status").textContent}});
        }})()""")
        state = json.loads(raw) if isinstance(raw, str) and raw.startswith("{") else {}
        check("点“上传并打开”后生成课程包", "已生成" in state.get("status", ""), state.get("status", "")[:120])
        time.sleep(6)   # 没有提示时一秒后、有提示时两秒半后，页面自己跳到这门课
        url = ev("location.href", False)
        title = ev("document.querySelector('#course-title') ? document.querySelector('#course-title').textContent : ''", False)
        saved = ev("Object.keys(JSON.parse(localStorage.getItem('lecture-web-courses') || '{}')).length", False)
        check("上传后自动打开这门课", isinstance(url, str) and "course=up-" in url and saved == 1, f"{title} · 已保存 {saved} 门课")
    finally:
        chrome.terminate()
        try:
            chrome.wait(timeout=5)
        except subprocess.TimeoutExpired:
            chrome.kill()
        server.shutdown()
    print("全部通过" if not bad else f"有 {len(bad)} 项没有通过")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
