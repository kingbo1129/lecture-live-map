"""课件定位：根据老师最近说的话，找出最相关的课件页。

说明：程序并不知道老师实际放映的是哪一页，只能按内容匹配出“最相关的一页”。
把握不足时返回 None，页面就不显示，宁可不显示也不显示错页。
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class SlideMatch:
    page: int
    score: float
    hits: tuple[str, ...]
    source: str  # content = 按内容匹配；inferred = 按大纲位置推断

    def as_dict(self) -> dict:
        return {"page": self.page, "score": self.score, "hits": list(self.hits),
                "source": self.source}


class SlideLocator:
    def __init__(self, pages: dict[int, dict], min_score: float = 4.0, infer_min_score: float = 2.0):
        # keywords: 这一页特有的词，命中记 2 分（两个字的记 1 分）
        # soft:     口语里常说的相关词，命中记 1 分，只用来补足，不足以单独命中
        # min_score:          全卷按内容匹配的门槛
        # infer_min_score:    已知老师所在章节时，在该章节页码范围内推断的门槛
        self.keywords: dict[int, list[str]] = {
            n: list(p.get("keywords", [])) for n, p in pages.items()
        }
        self.soft: dict[int, list[str]] = {
            n: list(p.get("soft", [])) for n, p in pages.items()
        }
        self.min_score = min_score
        self.infer_min_score = infer_min_score

    def locate(self, text: str, prev: int | None = None,
               hint_pages: list[int] | None = None) -> SlideMatch | None:
        scored: dict[int, tuple[float, list[str]]] = {}
        for n, kws in self.keywords.items():
            hits = [kw for kw in kws if kw in text]
            if hits:
                scored[n] = (sum(2.0 if len(kw) >= 3 else 1.0 for kw in hits), hits)
        if scored:
            best = max(s for s, _ in scored.values())
            if best >= self.min_score:
                cands = [n for n, (s, _) in scored.items() if s == best]
                page = self._pick(cands, prev)
                return SlideMatch(page, best, tuple(scored[page][1]), "content")
        return self._infer(text, prev, hint_pages)

    @staticmethod
    def _pick(cands: list[int], prev: int | None) -> int:
        if prev is not None and prev in cands:
            return prev  # 连续两段都能匹配时，不轻易跳页
        if prev is not None:
            return min(cands, key=lambda n: (abs(n - prev), n))
        return min(cands)

    def _infer(self, text: str, prev: int | None, hint_pages: list[int] | None) -> SlideMatch | None:
        """内容匹配不上时，按老师所在的大纲节点推断。

        只在把握足够时推断：
        - 上一页仍在这个节点的页码范围内：不动（连续讲解时不乱跳页）；
        - 否则只在这个节点的页码范围内重新打分（这里 soft 词也算分），
          有哪一页够 2 分就推断到那一页；
        - 一页都没命中、而范围只有一两页时，取第一页。范围宽又没线索就不猜。
        """
        if not hint_pages or len(hint_pages) != 2:
            return None
        lo, hi = hint_pages
        if prev is not None and lo <= prev <= hi:
            return SlideMatch(prev, 0.0, (), "inferred")
        scored: dict[int, tuple[float, list[str]]] = {}
        for n in range(lo, hi + 1):
            if n not in self.keywords:
                continue
            hits = [kw for kw in self.keywords[n] if kw in text]
            soft = [kw for kw in self.soft.get(n, []) if kw in text]
            if hits or soft:
                score = sum(2.0 if len(kw) >= 3 else 1.0 for kw in hits) + float(len(soft))
                scored[n] = (score, hits + soft)
        if scored:
            best = max(s for s, _ in scored.values())
            if best >= self.infer_min_score:
                cands = [n for n, (s, _) in scored.items() if s == best]
                page = self._pick(cands, prev)
                return SlideMatch(page, best, tuple(scored[page][1]), "inferred")
            return None
        if hi - lo <= 1:
            return SlideMatch(lo, 0.0, (), "inferred")
        return None
