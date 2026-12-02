"""术语纠正验收：统计已知误听写法被改对多少，并列出每一处替换供人工检查有没有改错。

用法：
    python3 tools/evaluate_terms.py
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.course import Course                                   # noqa: E402
from app.segmenter import split_sentences                       # noqa: E402
from app.term_corrector import TermCorrector                    # noqa: E402

DATA = ROOT / "data" / "cds701-lec3"
SLICE_SENTENCES = 132   # 回放切片用到的句子数


def main() -> None:
    course = Course(json.loads((DATA / "course_package.json").read_text(encoding="utf-8")), DATA)
    transcript = (DATA / "transcript_full.txt").read_text(encoding="utf-8")
    sents = split_sentences(transcript)
    corrector = TermCorrector(list(course.terms.values()))

    # 每条误听写法（不论风险等级）在切片里出现了几次
    all_rules = [(m["wrong"], m["risk"], t["id"])
                 for t in course.terms.values() for m in t.get("mishearings", [])]
    print(f"术语 {len(course.terms)} 个，误听写法 {len(all_rules)} 条"
          f"（safe {sum(1 for r in all_rules if r[1] == 'safe')}，"
          f"context {sum(1 for r in all_rules if r[1] == 'context')}）")

    slice_text = "".join(sents[:SLICE_SENTENCES])
    print("\n== 回放切片（前 132 句）里出现的已知误听写法 ==")
    hit_slice = 0
    fixed_slice = 0
    for wrong, risk, tid in all_rules:
        n = slice_text.count(wrong)
        if not n:
            continue
        hit_slice += n
        _, changes = corrector.correct(slice_text)
        done = sum(1 for c in changes if c.wrong == wrong)
        fixed_slice += done
        mark = "已纠正" if done else "未纠正"
        print(f"  [{risk:7s}] {wrong!r:14} -> {mark}  出现 {n} 次，纠正 {done} 次  （{tid}）")
    print(f"  合计：出现 {hit_slice} 次，自动纠正 {fixed_slice} 次")

    print("\n== 全文（574 句）里每一处自动替换，供人工检查有没有改错 ==")
    total = 0
    for i, raw in enumerate(sents):
        _, changes = corrector.correct(raw)
        for c in changes:
            total += 1
            a, b = max(0, c.start - 10), min(len(raw), c.end + 10)
            print(f"  第 {i:03d} 句  {c.wrong!r} -> {c.right!r}   …{raw[a:b]}…")
    print(f"  合计替换 {total} 处")


if __name__ == "__main__":
    main()
