// 把课堂转写切成句子。和 app/segmenter.py 对应。实时模式和回放模式共用：大脑每次拿到的是若干个完整句子。

export const LONG_SENTENCE = 75; // 超过这个长度的句子再按逗号切
export const CLAUSE_MIN = 30;     // 按逗号切时，每片至少攒够这么长
export const TAIL_MIN = 12;      // 结尾太短的碎片并回上一片

// 在标点之后切开，标点留在前一片的末尾（和 Python 的 re.split 配后行断言一样）。
// 注意不能用 matchAll：零宽匹配在每个位置都命中，会把句子切成单字再被并回去。
const SENT_END = /(?<=[。！？!?])/;
const CLAUSE_END = /(?<=[，,；;：:])/;

/** 返回去掉首尾空白的句子列表，标点保留在句尾。 */
export function splitSentences(text) {
  const out = [];
  for (let raw of text.split(SENT_END)) {
    raw = raw.trim();
    if (!raw) continue;
    if (raw.length <= LONG_SENTENCE) {
      out.push(raw);
      continue;
    }
    let buf = "";
    for (const clause of raw.split(CLAUSE_END)) {
      buf += clause;
      if (buf.length >= CLAUSE_MIN) {
        out.push(buf.trim());
        buf = "";
      }
    }
    if (buf.trim()) out.push(buf.trim());
  }
  return mergeTails(out);
}

export function mergeTails(sents) {
  const merged = [];
  for (const s of sents) {
    if (merged.length && s.length < TAIL_MIN) merged[merged.length - 1] += s;
    else merged.push(s);
  }
  return merged;
}
