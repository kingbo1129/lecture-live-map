"""术语纠正：把语音识别写错的术语，按课程包里的术语表改回来。

术语表里每条误听写法带有风险等级：
- safe    : 这个写法在正常中文里不会出现，直接替换。
- context : 这个写法本身也是正常的词（比如“金额”），要看上下文，
            第 1 步不自动替换，只记录下来供大脑判断。
"""
from dataclasses import dataclass

SHORT_NAME = {"knn": "KNN", "svm": "SVM", "kmeans": "K-means"}


@dataclass(frozen=True)
class Change:
    start: int
    end: int
    wrong: str
    right: str
    term_id: str


class TermCorrector:
    def __init__(self, glossary: list[dict], risk_levels: tuple[str, ...] = ("safe",)):
        rules = []
        for term in glossary:
            default = SHORT_NAME.get(term["id"], term["zh"])
            for m in term.get("mishearings", []):
                if m["risk"] in risk_levels and m["wrong"]:
                    rules.append((m["wrong"], m.get("to") or default, term["id"]))
        # 长写法优先，避免“知识向量机”被“知识向量”抢先改坏
        rules.sort(key=lambda r: -len(r[0]))
        self.rules = rules

    def correct(self, text: str) -> tuple[str, list[Change]]:
        changes: list[Change] = []
        taken: list[tuple[int, int]] = []
        for wrong, right, term_id in self.rules:
            start = 0
            while True:
                i = text.find(wrong, start)
                if i < 0:
                    break
                span = (i, i + len(wrong))
                if not any(span[0] < b and a < span[1] for a, b in taken):
                    changes.append(Change(i, span[1], wrong, right, term_id))
                    taken.append(span)
                start = span[1]
        changes.sort(key=lambda c: c.start)
        out, pos = [], 0
        for c in changes:
            out.append(text[pos:c.start])
            out.append(c.right)
            pos = c.end
        out.append(text[pos:])
        return "".join(out), changes

    @staticmethod
    def to_parts(text: str, changes: list[Change]) -> list[dict]:
        """把一句话拆成“普通文字 / 被纠正的术语”交替的片段，供页面标注。"""
        parts, pos = [], 0
        for c in changes:
            if c.start > pos:
                parts.append({"t": text[pos:c.start], "fix": None})
            parts.append({"t": c.right, "fix": c.wrong})
            pos = c.end
        if pos < len(text):
            parts.append({"t": text[pos:], "fix": None})
        return parts
