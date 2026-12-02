// 术语纠正：把语音识别写错的术语，按课程包里的术语表改回来。和 app/term_corrector.py 对应。
// 术语表里每条误听写法带有风险等级：
//   safe    : 这个写法在正常中文里不会出现，直接替换。
//   context : 这个写法本身也是正常的词，要看上下文，不自动替换，只记录下来供大脑判断。

const SHORT_NAME = { knn: "KNN", svm: "SVM", kmeans: "K-means" };

export class TermCorrector {
  constructor(glossary, riskLevels = ["safe"]) {
    const rules = [];
    for (const term of glossary) {
      const fallback = SHORT_NAME[term.id] ?? term.zh;
      for (const m of term.mishearings || []) {
        if (riskLevels.includes(m.risk) && m.wrong) rules.push([m.wrong, m.to || fallback, term.id]);
      }
    }
    // 长写法优先，避免“知识向量机”被“知识向量”抢先改坏
    rules.sort((a, b) => b[0].length - a[0].length);
    this.rules = rules;
  }

  /** 返回 {text, changes}；changes 每项 {start, end, wrong, right, term_id}，按位置排序 */
  correct(text) {
    const changes = [];
    const taken = [];
    for (const [wrong, right, termId] of this.rules) {
      let start = 0;
      for (;;) {
        const i = text.indexOf(wrong, start);
        if (i < 0) break;
        const span = [i, i + wrong.length];
        if (!taken.some(([a, b]) => span[0] < b && a < span[1])) {
          changes.push({ start: i, end: span[1], wrong, right, term_id: termId });
          taken.push(span);
        }
        start = span[1];
      }
    }
    changes.sort((a, b) => a.start - b.start);
    let out = "", pos = 0;
    for (const c of changes) {
      out += text.slice(pos, c.start) + c.right;
      pos = c.end;
    }
    return { text: out + text.slice(pos), changes };
  }

  /** 把一句话拆成“普通文字 / 被纠正的术语”交替的片段，供页面标注。 */
  static toParts(text, changes) {
    const parts = [];
    let pos = 0;
    for (const c of changes) {
      if (c.start > pos) parts.push({ t: text.slice(pos, c.start), fix: null });
      parts.push({ t: c.right, fix: c.wrong });
      pos = c.end;
    }
    if (pos < text.length) parts.push({ t: text.slice(pos), fix: null });
    return parts;
  }
}
