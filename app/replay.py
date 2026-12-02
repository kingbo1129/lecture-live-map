"""离线回放：把已有的课堂转写按段切开，配上大脑指令，生成回放计划。

第 1 步里大脑的指令来自 brain_script.json，是课前离线写好的，
不是实时生成的。实时模式（第 2 步起）由程序边听边调用大脑，
但产出的指令格式与这里完全相同。
"""
import json
from collections import defaultdict
from pathlib import Path

from .brain import normalize, validate_script
from .course import Course
from .segmenter import split_sentences
from .slide_locator import SlideLocator
from .term_corrector import TermCorrector


def build_replay(course: Course, transcript: str, script: list[dict]) -> dict:
    sentences = split_sentences(transcript)
    errors = validate_script(script, set(course.nodes), set(course.terms), max_sentence=len(sentences) - 1)
    if errors:
        raise ValueError("大脑指令不合格：\n" + "\n".join(errors))

    corrector = TermCorrector(list(course.terms.values()))
    locator = SlideLocator(course.pages)

    segments = []
    linked: dict[str, list[int]] = defaultdict(list)
    extra_nodes: dict[str, dict] = {}
    prev_page: int | None = None

    for i, entry in enumerate(script):
        a, b = entry["s"]
        rows, joined = [], []
        for idx in range(a, b + 1):
            raw = sentences[idx]
            text, changes = corrector.correct(raw)
            rows.append({
                "idx": idx,
                "raw": raw,
                "parts": corrector.to_parts(raw, changes),
                "changes": [{"from": c.wrong, "to": c.right, "term": c.term_id} for c in changes],
            })
            joined.append(text)

        # 先登记这段新增的节点，再定位课件页：
        # 要高亮的节点可能正是这段新增的，它自己没有页码，要顺着父节点往上找。
        for n in entry.get("add") or []:
            extra_nodes[n["id"]] = {
                "id": n["id"],
                "title": n["title"],
                "parent": n["parent"],
                "explain": n.get("explain", ""),
            }
        linked[entry["at"]].extend(range(a, b + 1))

        match = locator.locate("".join(joined), prev_page,
                               course.pages_of(entry["at"], extra_nodes))
        slide = match.as_dict() if match else None
        if match:
            prev_page = match.page

        segments.append({
            "i": i,
            "s": [a, b],
            "rows": rows,
            "slide": slide,
            "instruction": normalize(entry),
        })

    return {
        "course_id": course.id,
        "mode": "replay",
        "sentence_count": len(sentences),
        "used_sentence_count": script[-1]["s"][1] + 1,
        "segments": segments,
        "extra_nodes": list(extra_nodes.values()),
        "node_sentences": {k: sorted(set(v)) for k, v in linked.items()},
    }


def load_replay(data_root: Path, course_id: Path | str) -> dict:
    data_dir = Path(data_root) / course_id
    course = Course(json.loads((data_dir / "course_package.json").read_text(encoding="utf-8")), data_dir)
    transcript = (data_dir / "transcript_full.txt").read_text(encoding="utf-8")
    script = json.loads((data_dir / "brain_script.json").read_text(encoding="utf-8"))
    return build_replay(course, transcript, script)
