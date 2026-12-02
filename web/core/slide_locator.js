// 课件定位：根据老师最近说的话，找出最相关的课件页。和 app/slide_locator.py 对应。
// 程序并不知道老师实际放映的是哪一页，只能按内容匹配出“最相关的一页”。
// 把握不足时返回 null，页面就不显示，宁可不显示也不显示错页。

export class SlideLocator {
  // keywords: 这一页特有的词，命中记 2 分（两个字的记 1 分）
  // soft:     口语里常说的相关词，命中记 1 分，只用来补足，不足以单独命中
  // minScore:          全卷按内容匹配的门槛
  // inferMinScore:     已知老师所在章节时，在该章节页码范围内推断的门槛
  constructor(pages, minScore = 4.0, inferMinScore = 2.0) {
    this.keywords = new Map();
    this.soft = new Map();
    for (const [n, p] of pages) {
      this.keywords.set(Number(n), [...(p.keywords || [])]);
      this.soft.set(Number(n), [...(p.soft || [])]);
    }
    this.minScore = minScore;
    this.inferMinScore = inferMinScore;
  }

  /** 返回 {page, score, hits, source}（source：content 按内容匹配；inferred 按大纲位置推断）或 null */
  locate(text, prev = null, hintPages = null) {
    const scored = new Map();
    for (const [n, kws] of this.keywords) {
      const hits = kws.filter((kw) => text.includes(kw));
      if (hits.length) scored.set(n, { score: hits.reduce((s, kw) => s + (kw.length >= 3 ? 2.0 : 1.0), 0), hits });
    }
    if (scored.size) {
      const best = Math.max(...[...scored.values()].map((v) => v.score));
      if (best >= this.minScore) {
        const cands = [...scored].filter(([, v]) => v.score === best).map(([n]) => n);
        const page = SlideLocator._pick(cands, prev);
        return { page, score: best, hits: [...scored.get(page).hits], source: "content" };
      }
    }
    return this._infer(text, prev, hintPages);
  }

  static _pick(cands, prev) {
    if (prev !== null && prev !== undefined && cands.includes(prev)) return prev; // 连续两段都能匹配时，不轻易跳页
    if (prev !== null && prev !== undefined) return cands.reduce((a, b) => (Math.abs(b - prev) < Math.abs(a - prev) || (Math.abs(b - prev) === Math.abs(a - prev) && b < a) ? b : a));
    return Math.min(...cands);
  }

  // 内容匹配不上时，按老师所在的大纲节点推断。只在把握足够时推断。
  _infer(text, prev, hintPages) {
    if (!hintPages || hintPages.length !== 2) return null;
    const [lo, hi] = hintPages;
    if (prev !== null && prev !== undefined && lo <= prev && prev <= hi) return { page: prev, score: 0.0, hits: [], source: "inferred" };
    const scored = new Map();
    for (let n = lo; n <= hi; n++) {
      const kws = this.keywords.get(n);
      if (!kws) continue;
      const hits = kws.filter((kw) => text.includes(kw));
      const soft = (this.soft.get(n) || []).filter((kw) => text.includes(kw));
      if (hits.length || soft.length) {
        const score = hits.reduce((s, kw) => s + (kw.length >= 3 ? 2.0 : 1.0), 0) + soft.length;
        scored.set(n, { score, hits: hits.concat(soft) });
      }
    }
    if (scored.size) {
      const best = Math.max(...[...scored.values()].map((v) => v.score));
      if (best >= this.inferMinScore) {
        const cands = [...scored].filter(([, v]) => v.score === best).map(([n]) => n);
        const page = SlideLocator._pick(cands, prev);
        return { page, score: best, hits: [...scored.get(page).hits], source: "inferred" };
      }
      return null;
    }
    if (hi - lo <= 1) return { page: lo, score: 0.0, hits: [], source: "inferred" };
    return null;
  }
}

export const slideAsDict = (m) => (m ? { page: m.page, score: m.score, hits: [...m.hits], source: m.source } : null);
