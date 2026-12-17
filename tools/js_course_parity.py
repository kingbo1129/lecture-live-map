"""课件 → 课程包：Python 版（本地助手）和网页版（浏览器里）的结果对比。

规则部分两边各写了一份（app/course_builder.py 和 web/core/course_builder.js），这里确认它们算出一样的课程包。
抽取部分（读 PDF / PPTX / DOCX 的每页文字和书签）用 Python 的结果，只比较后面的规则。

用法：
    .venv/bin/python tools/js_course_parity.py [课件文件 …]
不带参数时用测试里造的 PDF 和 Word，再加上 ~/Desktop/DAIS博士 里的第一份课件 PDF。
"""
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import course_builder as cb  # noqa: E402
from tests.test_course_builder import make_docx, make_pdf  # noqa: E402


def deck_json(deck: cb.Deck, filename: str) -> dict:
    return {"kind": deck.kind, "title": deck.title, "filename": filename,
            "pages": [{"n": p.n, "title": p.title, "lines": p.lines} for p in deck.pages],
            "toc": [list(x) for x in deck.toc], "dividers": sorted(deck.dividers)}


def same(a, b, path="") -> list[str]:
    """逐项比较，返回不一样的地方。"""
    if isinstance(a, dict) and isinstance(b, dict):
        out = []
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                out.append(f"{path}.{k}: 只有一边有")
            else:
                out += same(a[k], b[k], f"{path}.{k}")
        return out
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            i = next((i for i, (x, y) in enumerate(zip(a, b)) if same(x, y)), min(len(a), len(b)))
            return [f"{path}: 数量不同（{len(a)} 对 {len(b)}），从第 {i} 项起：{a[i:i + 2]} 对 {b[i:i + 2]}"]
        return [d for i, (x, y) in enumerate(zip(a, b)) for d in same(x, y, f"{path}[{i}]")]
    return [] if a == b else [f"{path}: {a!r} 对 {b!r}"]


def check(src: Path) -> bool:
    deck = cb.extract(src)
    py_pkg, py_warn = cb.build_package(deck, src.name)
    with tempfile.TemporaryDirectory() as d:
        dj = Path(d) / "deck.json"
        dj.write_text(json.dumps(deck_json(deck, src.name), ensure_ascii=False), encoding="utf-8")
        # id 里带原文件的摘要，网页版要自己读一遍文件
        raw = subprocess.run(["node", str(ROOT / "tools" / "js_course_build.mjs"), str(dj), str(src)], capture_output=True, text=True, check=True).stdout
    js = json.loads(raw)
    js_pkg, js_warn = js["package"], js["warnings"]
    diffs = same(py_pkg, js_pkg)
    warn_diffs = same(py_warn, js_warn)
    print(f"{src.name}: {py_pkg['slide_count']} 页、{len(py_pkg['outline'])} 个一级章节、{len(py_pkg['glossary'])} 条术语；"
          f"课程包{'完全一致' if not diffs else f'有 {len(diffs)} 处不同'}，提示{'一致' if not warn_diffs else warn_diffs}")
    for line in diffs[:25]:
        print("   ", line[:300])
    return not diffs and not warn_diffs


def main() -> None:
    files = [Path(x) for x in sys.argv[1:]]
    if not files:
        files = []
        with tempfile.TemporaryDirectory() as d:
            make_pdf(Path(d) / "lec.pdf")
            make_docx(Path(d) / "book.docx")
            for f in ("lec.pdf", "book.docx"):
                (Path("/tmp") / f"parity-{f}").write_bytes((Path(d) / f).read_bytes())
                files.append(Path("/tmp") / f"parity-{f}")
        extra = sorted((Path.home() / "Desktop" / "DAIS博士").rglob("*.pdf"))
        if extra:
            files.append(extra[0])
    ok = [check(f) for f in files]
    print("全部一致" if all(ok) else "有不一致的地方")
    sys.exit(0 if all(ok) else 1)


if __name__ == "__main__":
    main()
