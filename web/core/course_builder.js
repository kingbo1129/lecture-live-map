// 网页版：在浏览器里把课件（PDF / PPTX / DOCX）变成课程包。
// 和 app/course_builder.py 对应，规则部分一行一行照搬：章节、每页关键词、术语表都按同样的算法算。
// 不需要大脑，也不需要本地助手；课件不出这台电脑。
//
// 用到的两样东西都放在 web/vendor 里，第一次上传课件时才加载：
//   pdfjs      读 PDF 的文字、字号和书签
//   jieba      中文分词（和 Python 版同一个词典），算关键词要用
//
// 本地助手版仍然走服务端的 /api/course/upload（还能让大脑在后台补术语解释）；这里是给“没有本地助手”的网页版用的。

/* ---------- 小工具 ---------- */

/** MD5（十六进制）。中文术语的编号和 Python 版保持一致，要用同一种摘要。 */
function md5Hex(input) {
  const K = [], S = [7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22, 5, 9, 14, 20, 5, 9, 14, 20, 5, 9, 14, 20, 5, 9, 14, 20,
    4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23, 6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21];
  for (let i = 0; i < 64; i += 1) K[i] = Math.floor(Math.abs(Math.sin(i + 1)) * 4294967296) | 0;
  const data = new Uint8Array((((input.length + 8) >> 6) << 6) + 64);
  data.set(input);
  data[input.length] = 0x80;
  const view = new DataView(data.buffer);
  // 末尾 8 个字节是原长度（位数）的低 32 位和高 32 位，和消息字一样按小端存
  view.setUint32(data.length - 8, (input.length << 3) >>> 0, true);
  view.setUint32(data.length - 4, Math.floor(input.length / 536870912), true);
  let a0 = 0x67452301, b0 = 0xefcdab89, c0 = 0x98badcfe, d0 = 0x10325476;
  for (let off = 0; off < data.length; off += 64) {
    const M = new Int32Array(16);
    for (let i = 0; i < 16; i += 1) M[i] = view.getInt32(off + i * 4, true);
    let A = a0, B = b0, C = c0, D = d0;
    for (let i = 0; i < 64; i += 1) {
      let F, g;
      if (i < 16) { F = (B & C) | (~B & D); g = i; }
      else if (i < 32) { F = (D & B) | (~D & C); g = (5 * i + 1) % 16; }
      else if (i < 48) { F = B ^ C ^ D; g = (3 * i + 5) % 16; }
      else { F = C ^ (B | ~D); g = (7 * i) % 16; }
      F = (F + A + K[i] + M[g]) | 0;
      A = D; D = C; C = B;
      B = (B + ((F << S[i]) | (F >>> (32 - S[i])))) | 0;
    }
    a0 = (a0 + A) | 0; b0 = (b0 + B) | 0; c0 = (c0 + C) | 0; d0 = (d0 + D) | 0;
  }
  const out = new Uint8Array(16);
  [a0, b0, c0, d0].forEach((v, i) => new DataView(out.buffer).setInt32(i * 4, v, true));
  return [...out].map((b) => b.toString(16).padStart(2, "0")).join("");
}

const textOf = (p) => p.lines.join("\n");
const stem = (name) => clean(name.replace(/\.[^.]*$/, ""));

const GROUP_PAGES = 8;        // 没有书签也没有章节页时，每几页算一章；一章太长时也按这个页数切二级小节
const SUBSPLIT_ABOVE = 18;    // 一章超过这么多页就切成二级小节
const KEYWORDS_PER_PAGE = 8;
const SOFT_PER_PAGE = 8;
const MAX_TITLE = 36;
const MAX_LINE = 70;

const STOP_ZH = new Set("的 了 是 在 和 与 及 或 等 这 那 这个 那个 我们 你们 可以 一个 一些 这些 那些 以及 就是 如果 那么 所以 因为 但是 然后 进行 通过 使用 不是 可能 或者 没有 对于 关于 由于 从而 并且 而且 还有 其中 这里 什么 怎么 如何 需要 已经 各种 比如 例如 注意 问题 方法 情况 方面 部分 内容 方式 这样 非常 更多 不同 其他 之后 今天 老师 同学 大家 一下 还是 以及 需 要求 时间 结果 目标 过程 关系 特点 主要 常用 简单 重要 实际 当前 整体 直接 具体 明显 一般 通常 往往 数据 模型 工具 应用 实现 步骤 本章 小节 小结 算法 流程 介绍 说明 概述 总结 目的 用途".split(" "));
const STOP_EN = new Set("the of and or to in for with on at by from as is are was be been this that these those it its an a we you they he she not can will may should would could into about more most other some such than then there their our your also which who when where what how why all any each new old use used using based given big small correct warning note example examples model models only look good best better bad one two three first second third see different same high low large many often sometimes very never well way also per vs e.g i.e etc make made find show shown shown following based called call called given take taken get got keep kept work works working run running file files list table if so no yes do does did has have had automatically optimization network networks neural support photo tree trees record records learn cross values value nearest neighbors attribute attributes feature features label labels class classes vector machine machines learning training set learning training test selection parameter value function problem method example output input number result feature sample machine algorithm class type case way step point part figure table page note chapter slide user application performance error rate weight vector matrix tool task tool process product system tool tool".split(" "));

const LATIN = /[A-Za-z][A-Za-z0-9+\-.]{1,23}[A-Za-z0-9]|[A-Za-z]{2,}/g;
const NUMBER_ONLY = /^[\d\s.\-%:/]+$/;
const CJK = /[\u4e00-\u9fff]/;
const ZH_RUN = /[\u4e00-\u9fff]+/g;
const WS = /\s+/g;

// Python 正则里的 \b 把汉字也算作“单词字符”（“机SVM”之间没有边界），浏览器里的 \b 只认英文字母和数字。这里按 Python 的意思写。
const B_LEFT = "(?<![\\p{L}\\p{N}_])";
const B_RIGHT = "(?![\\p{L}\\p{N}_])";

const clean = (text) => (text || "").normalize("NFKC").replace(WS, " ").trim();
const len = (text) => [...text].length;
const cut = (text, n) => [...text].slice(0, n).join("");
const cjkCount = (text, word) => text.split(word).length - 1;   // 不重叠的出现次数，同 Python 的 findall(字面量)

/* ---------- 分词（jieba，WebAssembly） ---------- */

// 常见的课程用语，分词词典里容易切碎的先登记上；课件的标题也会在运行时加进去
const LEXICON = "过拟合 欠拟合 交叉验证 超参数 训练集 测试集 验证集 决策树 支持向量机 朴素贝叶斯 神经网络 人工神经网络 特征值 特征向量 损失函数 梯度下降 泛化能力 决策边界 超平面 核函数 聚类分析 逻辑回归 线性回归 概率模型 数据挖掘 机器学习 深度学习 强化学习 监督学习 无监督学习 半监督 迁移学习 随机森林 维度灾难 特征选择 样本空间 类别标签 混淆矩阵 准确率 召回率 精确度 熵 信息增益 划分标准 剪枝处理 叶子节点 训练阶段 测试阶段 应用阶段 输入层 隐藏层 输出层 激活函数 权重更新 反向传播 学习率 批量大小 迭代次数 早停法 正则化 嵌套交叉验证 网格搜索 随机搜索 布尔搜索 启发式搜索 生成模型 判别模型 参数模型 非参数 近邻算法 距离度量 欧氏距离 曼哈顿 余弦相似度 一句话解释 举个例子 注意事项 适用场景".split(" ");

let jieba = null;

/** 第一次用到分词时才加载（约 4 MB）。在 Node 里跑测试时没有 fetch，直接读文件。 */
export async function loadJieba() {
  if (jieba) return jieba;
  const base = new URL("../vendor/jieba/", import.meta.url);
  const mod = await import("../vendor/jieba/jieba_rs_wasm.js");
  const wasm = new URL("jieba_rs_wasm_bg.wasm", base);
  if (typeof document === "undefined") {
    const { readFileSync } = await import("node:fs");
    await mod.default({ module_or_path: readFileSync(wasm) });
  } else {
    const res = await fetch(wasm);
    if (!res.ok) throw new Error(`分词组件下载失败（${res.status}）`);
    await mod.default({ module_or_path: new Uint8Array(await res.arrayBuffer()) });
  }
  for (const w of LEXICON) mod.add_word(w, 2000);
  jieba = mod;
  return mod;
}

async function tokens(text) {
  const j = await loadJieba();
  const out = [];
  for (const part of text.split(/[^A-Za-z0-9\u4e00-\u9fff+.]+/)) {
    if (CJK.test(part)) for (const w of j.cut(part)) if (len(w) >= 2) out.push(w);
    for (const m of part.matchAll(LATIN)) if (len(m[0]) >= 2) out.push(m[0]);
  }
  return out.filter((w) => !NUMBER_ONLY.test(w) && !STOP_EN.has(w.toLowerCase()) && !STOP_ZH.has(w));
}

/** 标题里的词（“超平面与间隔”“幂指数语料库”）先告诉分词器，正文里就不会被切碎。 */
async function learnTitles(pages) {
  await tokens("预热");   // 先把分词组件加载好
  const j = await loadJieba();
  for (const p of pages) {
    for (const part of (p.title || "").split(/[^\u4e00-\u9fff]+/)) {
      const run = part.match(ZH_RUN)?.[0];
      if (!run) continue;
      if (len(run) >= 3 && len(run) <= 8) j.add_word(run, 1200);          // 整个标题短语
      const chars = [...run];
      for (let i = 0; i < chars.length; i += 1) {                         // 标题短语里连续的 3 到 5 个字也可能是词：交叉验证、支持向量机
        for (const n of [3, 4, 5]) if (i + n <= chars.length) j.add_word(chars.slice(i, i + n).join(""), 600);
      }
    }
  }
}

/* ---------- 关键词 ---------- */

/** 每一页的关键词（这页特有）和口语常用词（这页常出现）；顺便给出全局词频和分布，术语表也用。 */
async function termTable(pages) {
  await learnTitles(pages);
  const counts = [];
  for (const p of pages) {
    const c = new Map();
    for (const w of await tokens(p.title + "。" + textOf(p))) c.set(w, (c.get(w) || 0) + 1);
    counts.push(c);
  }
  const n = Math.max(1, pages.length);
  const df = new Map(), inPage = new Map(), tf = new Map();
  pages.forEach((p, i) => {
    for (const [w, k] of counts[i]) {
      df.set(w, (df.get(w) || 0) + 1);
      tf.set(w, (tf.get(w) || 0) + k);
      if (!inPage.has(w)) inPage.set(w, new Set());
      inPage.get(w).add(p.n);
    }
  });
  const common = new Set([...df].filter(([, d]) => d >= Math.max(4, n * 0.6)).map(([w]) => w));   // 大部分页都有的词，区分不了章节
  const out = {};
  pages.forEach((p, i) => {
    const scored = [];
    for (const [w, k] of counts[i]) {
      if (common.has(w) || len(w) > 24) continue;
      // 两个字的中文词只出现一次多半是碎屑（“太小”“容易”），除非它就在标题里
      if (len(w) === 2 && CJK.test(w) && k === 1 && !p.title.includes(w)) continue;
      const boost = !CJK.test(w) ? 1.5 : (len(w) >= 3 ? 1.2 : 1.0);
      scored.push({ s: Math.round(k * Math.log2(1 + n / df.get(w)) * boost * 1e9) / 1e9, k, w });   // 取 9 位小数：两边算对数末位可能差一点，不该影响排序
    }
    scored.sort((a, b) => b.s - a.s || b.k - a.k || (a.w < b.w ? -1 : a.w > b.w ? 1 : 0));
    const keywords = scored.slice(0, KEYWORDS_PER_PAGE).map((x) => x.w);
    const soft = [...scored].sort((a, b) => b.k - a.k || b.s - a.s).slice(0, SOFT_PER_PAGE).map((x) => x.w).filter((w) => !keywords.includes(w));
    out[p.n] = { keywords, soft };
  });
  return { table: out, tf, df, inPage };
}

/* ---------- 术语表 ---------- */

function firstSentence(text, term) {
  const idx = text.indexOf(term);
  if (idx < 0) return "";
  const marks = "。！？；\n";
  let start = 0;
  for (const p of marks) start = Math.max(start, text.lastIndexOf(p, idx - 1) + 1);
  let end = text.length;
  for (const p of marks) {
    const i = text.indexOf(p, idx + len(term));
    if (i >= 0) end = Math.min(end, i + 1);
  }
  return cut(text.slice(start, end).trim(), MAX_LINE);
}

function byCount(a, b) { return b[1] - a[1] || (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0); }

/** 规则抽取：英文名、和英文名写在一起的中文名（支持向量机（SVM））、多处出现的中文专业词。 */
function glossary(pages, tf, inPage) {
  const full = pages.map((p) => p.title + "\n" + textOf(p)).join("\n");
  const terms = new Map();
  const capPhrase = new RegExp(`${B_LEFT}([A-Z][a-z]{2,}(?:\\s+[A-Z][a-z]{2,}){1,3})${B_RIGHT}`, "gu");
  for (const p of pages) {
    for (const m of (p.title + "\n" + textOf(p)).matchAll(capPhrase)) {
      if (!inPage.has(m[1])) inPage.set(m[1], new Set());
      inPage.get(m[1]).add(p.n);
    }
  }
  const add = (termId, zh, en) => {
    if (terms.has(termId) || !(zh || en)) return;
    const pagesSet = new Set([...(inPage.get(zh) || []), ...(inPage.get(en) || [])]);
    terms.set(termId, { id: termId, zh, en, gloss: firstSentence(full, zh || en), pages: [...pagesSet].sort((a, b) => a - b).slice(0, 12), mishearings: [] });
  };
  for (const m of full.matchAll(/([\u4e00-\u9fff]{2,10})\s*[（(]\s*([A-Za-z][A-Za-z0-9\-+]{0,11})\s*[）)]/g)) {
    if (!STOP_EN.has(m[2].toLowerCase())) add("t-" + m[2].toLowerCase(), m[1], m[2]);
  }
  for (const m of full.matchAll(new RegExp(`${B_LEFT}([A-Za-z][A-Za-z0-9\\-+]{1,11})\\s*[（(]\\s*([\\u4e00-\\u9fff]{2,10})\\s*[）)]`, "gu"))) {
    if (!STOP_EN.has(m[1].toLowerCase())) add("t-" + m[1].toLowerCase(), m[2], m[1]);
  }
  // 首字母大写的英文短语才是术语（Logistic Regression、Random Forest）；单独的 Logistic、Random 是切碎的碎片
  const phraseWords = new Map();
  for (const m of full.matchAll(capPhrase)) {
    const phrase = m[1];
    if (phrase.includes(" ")) {
      tf.set(phrase, (tf.get(phrase) || 0) + 1);
      for (const word of phrase.split(/\s+/)) phraseWords.set(word, (phraseWords.get(word) || 0) + 1);
    }
  }
  const singleCap = new Set([...phraseWords].filter(([w, c]) => !CJK.test(w) && cjkCount(full, w) <= c * 1.25).map(([w]) => w));
  // 单独的形容词（Logistic、Dimensionality）总是紧挨着另一个英文词：也是碎片
  for (const m of full.matchAll(new RegExp(`${B_LEFT}([A-Z][a-z]{2,})${B_RIGHT}`, "gu"))) {
    const w = m[1];
    const total = cjkCount(full, w);
    const esc = w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const adjacent = (full.match(new RegExp(`${B_LEFT}[A-Za-z]+\\s+${esc}${B_RIGHT}|${B_LEFT}${esc}\\s+[A-Za-z]+${B_RIGHT}`, "gu")) || []).length;
    if (!CJK.test(w) && total && adjacent >= total * 0.8 && !new RegExp(`[\\u4e00-\\u9fff]\\s*${esc}`).test(full)) singleCap.add(w);
  }
  for (const [w, count] of [...tf].sort(byCount)) {
    if (terms.size >= 40 || CJK.test(w) || count < 2 || (inPage.get(w) || new Set()).size < 2) continue;
    if (singleCap.has(w)) continue;
    const lowerCount = cjkCount(full, w.toLowerCase()), selfCount = cjkCount(full, w);
    // “tree”“support”“record”这种普通英文单词，在课文里多半是小写：不是术语。首字母大写的（Validation）和缩写才算
    if (!(/^[^a-z]*$/.test(w) && /[A-Z]/.test(w)) && len(w) < 12 && lowerCount >= selfCount * 0.5) continue;
    add("t-" + w.toLowerCase(), "", w);
  }
  for (const [w, count] of [...tf].sort(byCount)) {
    if (terms.size >= 60 || !CJK.test(w) || !(len(w) >= 3 && len(w) <= 8) || count < 3 || (inPage.get(w) || new Set()).size < 3) continue;
    if ([...terms.values()].some((t) => t.zh && (w.includes(t.zh) || t.zh.includes(w)))) continue;
    add("t-" + md5Hex(new TextEncoder().encode(w)).slice(0, 8), w, "");
  }
  return [...terms.values()];
}

/* ---------- 组装 ---------- */

const slug = (text) => (text.normalize("NFKD").replace(/[^0-9A-Za-z]+/g, "-").replace(/^-+|-+$/g, "").toLowerCase() || "course");

/** 候选章节页里有的挨得太近（一张内容页也只有标题）。挑出页码至少隔 gap 页、总数最多的一组；
 *  标题里没有出现过的新词（新章节才有的新名词）的页优先。 */
function pickDividers(found, gap = 3) {
  if (found.length < 2) return found;
  const seen = new Set();
  const weights = found.map((p) => {
    const words = new Set((p.title.match(/[A-Za-z]{3,}/g) || []).map((w) => w.toLowerCase()));
    const w = [...words].some((x) => seen.has(x)) ? 1.0 : 1.5;
    for (const x of words) seen.add(x);
    return w;
  });
  const n = found.length;
  const best = new Array(n + 1).fill(0);
  const keep = new Array(n).fill(false);
  const prev = (i) => { let j = i - 1; while (j > 0 && found[j - 1].n > found[i - 1].n - gap) j -= 1; return j; };
  for (let i = 1; i <= n; i += 1) best[i] = Math.max(weights[i - 1] + best[prev(i)], best[i - 1]);
  let i = n;
  while (i > 0) {
    const j = prev(i);
    if (weights[i - 1] + best[j] >= best[i - 1]) { keep[i - 1] = true; i = j; } else i -= 1;
  }
  return found.filter((_, k) => keep[k]);
}

/** 章节的三个来源，依次尝试：书签或分节 → 章节页 → 按固定页数分组。
 *  章节页指“只有标题、几乎没有正文”的页。 */
function chapters(deck, pages) {
  if (deck.toc.length) return { toc: deck.toc, warnings: [] };
  const limit = Math.max(3, Math.floor(pages.length / 2));
  const first = pages[0].n;
  const bodyLen = (p) => p.lines.reduce((s, x) => s + len(x), 0);
  const spaced = (list) => {
    const chosen = pickDividers(list);
    return chosen.length >= 2 && chosen.length <= limit ? chosen : [];
  };
  let chosen = spaced(pages.filter((p) => p.n !== first && p.title && bodyLen(p) <= 45 && CJK.test(p.title) && /[A-Za-z]{3,}/.test(p.title)));
  if (!chosen.length) chosen = spaced(pages.filter((p) => p.n !== first && p.title && bodyLen(p) <= 12));
  if (chosen.length) {
    deck.dividers = new Set(chosen.map((p) => p.n));
    return { toc: chosen.map((p) => [1, p.title, p.n]), warnings: [] };
  }
  return {
    toc: pages.map((p, i) => [p, i]).filter(([, i]) => i % GROUP_PAGES === 0).map(([p, i]) => [1, p.title || `第 ${i + 1} 部分`, p.n]),
    warnings: ["课件没有书签，也没有找到章节页，按每几页一组划分章节，章节名取该组第一页的标题。"],
  };
}

/** 包了一层却只有一个孩子的章节，提上来。 */
function compact(nodes) {
  const out = [];
  for (const node of nodes) {
    node.children = compact(node.children);
    if (["", "无标题", "（无标题）"].includes(node.title) && node.children.length === 1) {
      const child = node.children[0];
      child.id = node.id;
      out.push(child);
    } else out.push(node);
  }
  return out;
}

/** 课件（已经抽好每页文字）→ 课程包。返回 {package, warnings}。 */
export async function buildPackage(deck, options = {}) {
  const pages = deck.pages.filter((p) => p.title || p.lines.length);
  if (!pages.length) throw new Error("这份课件里没有读到文字。如果是扫描件（图片版 PDF），需要先做文字识别");
  const { table: terms, tf, inPage } = await termTable(pages);
  const { toc, warnings } = chapters(deck, pages);
  const starts = [];
  for (const [level, name, start] of toc) {
    if ((!starts.length || start > starts[starts.length - 1][2]) && start <= pages[pages.length - 1].n) starts.push([level, name, start]);
  }
  if (!starts.length) starts.push([1, pages[0].title || "课程内容", pages[0].n]);
  // 第一个书签之前的页（封面、目录）不算正文，后面挂到第一章
  const outline = [];
  const ranges = [];
  if (starts[0][2] > pages[0].n + 1) {   // 封面之后、第一章之前的页（算法地图、课程安排）单独成一章
    const pre = { id: "sec0", title: "课程概览", pages: [pages.length > 1 ? pages[1].n : pages[0].n, starts[0][2] - 1], explain: "", children: [] };
    outline.push(pre);
    ranges.push([pre, pre.pages[0], pre.pages[1]]);
  }
  starts.forEach(([level, name, start], i) => {
    const end = i + 1 < starts.length ? starts[i + 1][2] - 1 : pages[pages.length - 1].n;
    const node = { id: `sec${i + 1}`, title: cut(name, MAX_TITLE), pages: [start, Math.max(start, end)], explain: "", children: [] };
    const parent = level >= 2 && outline.length && outline[outline.length - 1].children !== null ? outline[outline.length - 1].children : outline;
    parent.push(node);
    ranges.push([node, start, end]);
  });
  for (const p of pages) {
    if (!p.lines.length && !p.title) continue;
    const range = ranges.find(([, lo, hi]) => lo <= p.n && p.n <= hi);
    if (!range) continue;   // 第一个书签之前的页
    // 章节页本身和封面不单独占节点：章节标题已经是它的标题
    const bodyLen = p.lines.reduce((s, x) => s + len(x), 0);
    if (p.n === pages[0].n || deck.dividers.has(p.n) || (bodyLen === 0 && ranges.some(([, lo]) => p.n === lo))) continue;
    range[0].children.push({ id: `p${p.n}`, title: cut(p.title || `第 ${p.n} 页`, MAX_TITLE), pages: [p.n, p.n], explain: cut(p.lines.slice(0, 2).join(" "), MAX_LINE), children: [] });
  }
  for (const [node] of ranges) {
    const kids = node.children;
    if (kids.length > SUBSPLIT_ABOVE) {   // 一章太长，页面里翻不到底：按页数切成二级小节
      node.children = [];
      for (let i = 0; i < kids.length; i += GROUP_PAGES) {
        const g = kids.slice(i, i + GROUP_PAGES);
        const first = g[0].pages[0], last = g[g.length - 1].pages[0];
        node.children.push({ id: `${node.id}-${first}`, title: cut(`${cut(g[0].title, MAX_TITLE - 8)}（第 ${first}–${last} 页）`, MAX_TITLE), pages: [first, last], explain: g[0].explain, children: g });
      }
    }
    if (!node.explain) node.explain = node.children.length ? node.children[0].explain : "";
  }
  const tree = compact(outline);
  if (!tree.length) throw new Error("没能从课件里整理出大纲");
  return {
    package: {
      id: "up-" + cut(slug(options.filename || deck.title), 24) + "-" + md5Hex(deck.bytes).slice(0, 6),
      title: cut(deck.title, 60), teacher: options.teacher || "", language: options.language || "zh",
      slide_count: pages[pages.length - 1].n,
      outline: tree,
      glossary: glossary(pages, tf, inPage),
      pages: pages.map((p) => ({ n: p.n, title: cut(p.title || `第 ${p.n} 页`, MAX_TITLE),
        points: [...(p.title ? [p.title] : []), ...p.lines.slice(0, 4)].map((x) => cut(x, MAX_LINE)), ...terms[p.n] })),
    },
    warnings,
  };
}

/* ---------- 抽取：PDF ---------- */

/** PowerPoint 导出的书签是“幻灯片 3: 标题”“Slide 3: Title”，去掉前面的编号。 */
const bookmarkTitle = (name) => clean(name.replace(/^(幻灯片|Slide|Slideshow|Page)\s*\d+\s*[:：.\-]?\s*/i, ""));

/** 每一页都出现的短文字（页眉、页脚、课程名）和单独的页码不算内容。 */
function dropRepeats(pages) {
  const counts = new Map();
  for (const p of pages) for (const line of new Set(p.lines.filter((x) => len(x) <= 30))) counts.set(line, (counts.get(line) || 0) + 1);
  const common = new Set([...counts].filter(([, c]) => pages.length >= 4 && c >= Math.max(3, Math.trunc(pages.length * 0.6))).map(([line]) => line));
  for (const p of pages) p.lines = p.lines.filter((x) => !common.has(x) && !NUMBER_ONLY.test(x));
}

/** 读 PDF：每页按行取文字和字号，最大字号的一两行当标题；书签当章节。 */
export async function extractPdf(bytes, name, onProgress = () => {}) {
  // 旧一点的 Safari 没有 Promise.try，pdf.js 启动要用；先补上再加载
  if (!Promise.try) Promise.try = (fn, ...args) => new Promise((resolve) => resolve(fn(...args)));
  const pdfjs = await import("../vendor/pdfjs/build/pdf.min.mjs");
  const base = new URL("../vendor/pdfjs/", import.meta.url);
  pdfjs.GlobalWorkerOptions.workerSrc = new URL("build/pdf.worker.min.mjs", base).href;
  // pdf.js 会接管传进去的数据，所以给它一份副本，原文件还要留着算课程包编号
  const task = pdfjs.getDocument({ data: bytes.slice(),
    cMapUrl: new URL("cmaps/", base).href, cMapPacked: true, standardFontDataUrl: new URL("standard_fonts/", base).href, isEvalSupported: false });
  const doc = await task.promise;
  const total = doc.numPages;
  // 书签：层级按嵌套深度算，起始页由跳转目标解析出来
  const bookmarks = new Map();
  let toc = [];
  const walkOutline = async (items, level) => {
    for (const item of items || []) {
      const raw = clean(item.title);
      let ref = item.dest;
      if (typeof ref === "string") { try { ref = await doc.getDestination(ref); } catch (e) { ref = null; } }
      let pno = 0;
      if (Array.isArray(ref)) { try { pno = (await doc.getPageIndex(ref[0])) + 1; } catch (e) { pno = 0; } }
      if (raw && pno >= 1 && pno <= total) {
        const title = bookmarkTitle(raw);
        if (!bookmarks.has(pno)) bookmarks.set(pno, title);
        toc.push([Math.min(level, 3), cut(title, MAX_TITLE), pno]);
      }
      await walkOutline(item.items, level + 1);
    }
  };
  try { await walkOutline(await doc.getOutline(), 1); } catch (e) { /* 没有书签 */ }
  // 逐页都有一个书签（PowerPoint 导出的 PDF 常这样）：书签只用来取标题，章节另外判断
  if (bookmarks.size >= total * 0.6) toc = [];
  const pages = [];
  let blank = 0;   // 一个文字块都没有的页
  for (let i = 1; i <= total; i += 1) {
    onProgress(i, total);
    const page = await doc.getPage(i);
    const viewport = page.getViewport({ scale: 1 });
    const content = await page.getTextContent();
    if (!content.items.some((it) => it.str && it.str.trim())) blank += 1;
    // 一行 = 基线高度相同（上下差不多半个字）的几段文字；按页面上从上到下的顺序排
    const lines = [];
    for (const item of content.items) {
      if (!item.str || !item.str.trim()) continue;
      const [x, y] = pdfjs.Util.transform(viewport.transform, item.transform).filter((_, k) => k === 4 || k === 5);
      const size = Math.hypot(item.transform[2], item.transform[3]);
      const last = lines[lines.length - 1];
      if (last && Math.abs(y - last.y) <= Math.max(last.size, size) * 0.4) { last.size = Math.max(last.size, size); last.parts.push([x, item.str]); }
      else lines.push({ y, size, parts: [[x, item.str]] });
    }
    const rows = lines.map((l) => ({ y: l.y, size: l.size, text: clean(l.parts.sort((a, b) => a[0] - b[0]).map((p) => p[1]).join("")) })).filter((l) => l.text);
    rows.sort((a, b) => a.y - b.y);   // 页面坐标的 y 轴向下，小的在上面
    let title = "", head = [];
    if (rows.length) {
      const topFont = Math.max(...rows.map((l) => l.size));
      head = rows.filter((l) => l.size >= topFont - 0.6).slice(0, 2);
      title = cut(clean(head.map((l) => l.text).join(" ")), MAX_TITLE) || cut(rows[0].text, MAX_TITLE);
    }
    let body = rows.filter((l) => !head.includes(l)).map((l) => l.text);
    if (bookmarks.get(i)) {
      // 书签里的标题更干净：把正文里重复的那行去掉
      const label = bookmarks.get(i);
      if (title && (label.startsWith(title) || title.startsWith(label))) body = body.filter((x) => !(x.startsWith(title) || title.startsWith(x)));
      title = label;
    }
    pages.push({ n: i, title, lines: body });
  }
  dropRepeats(pages);
  let meta = "";
  try { meta = clean((await doc.getMetadata()).info?.Title || ""); } catch (e) { /* 没有元数据 */ }
  const coverText = pages.length ? [pages[0].title, ...pages[0].lines.slice(0, 3)].join(" ") : "";
  const words = (meta.match(/[A-Za-z]{4,}|[\u4e00-\u9fff]{2,}/g) || []).slice(0, 6);
  if (meta && !words.some((w) => coverText.includes(w))) meta = "";   // 元数据里的标题是模板残留，和封面对不上
  task.destroy();
  const warnings = [];
  if (total >= 3 && blank >= total * 0.4) {
    warnings.push(`这份 PDF 有 ${blank} / ${total} 页读不到文字，多半是文件里没有嵌入字体。网页版只能读到书签里的标题，`
      + "正文、术语和章节会不全。可以用本地助手版生成课程包，或者用 PowerPoint / Word 重新导出一次 PDF（导出时选“嵌入字体”），再上传。");
  }
  return { kind: "pdf", title: cut(meta || (pages.length ? pages[0].title : "") || stem(name), 60), pages, bytes, toc, dividers: new Set(), warnings };
}

/* ---------- 抽取：PPTX、DOCX（都是 zip 包里的 XML） ---------- */

/** 读 zip 里的文件。只用浏览器自带的解压能力，不引第三方库。 */
async function readZip(bytes) {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  let end = -1;
  for (let i = bytes.length - 22; i >= Math.max(0, bytes.length - 66000); i -= 1) if (view.getUint32(i, true) === 0x06054b50) { end = i; break; }
  if (end < 0) throw new Error("这个文件不是有效的 PPTX / DOCX（读不到压缩包目录）");
  const count = view.getUint16(end + 10, true), start = view.getUint32(end + 16, true);
  const files = new Map();
  const decoder = new TextDecoder();
  let at = start;
  for (let i = 0; i < count; i += 1) {
    const method = view.getUint16(at + 10, true), packed = view.getUint32(at + 20, true), size = view.getUint32(at + 24, true);
    const nameLen = view.getUint16(at + 28, true), extraLen = view.getUint16(at + 30, true), commentLen = view.getUint16(at + 32, true);
    const local = view.getUint32(at + 42, true);
    const name = decoder.decode(bytes.subarray(at + 46, at + 46 + nameLen));
    at += 46 + nameLen + extraLen + commentLen;
    if (name.endsWith("/")) continue;
    const dataStart = local + 30 + view.getUint16(local + 26, true) + view.getUint16(local + 28, true);
    files.set(name, { method, packed: bytes.subarray(dataStart, dataStart + packed), size });
  }
  const out = new Map();
  for (const [name, entry] of files) {
    if (entry.method === 0) { out.set(name, entry.packed); continue; }
    if (entry.method !== 8) throw new Error(`读不了压缩方式 ${entry.method}：${name}`);
    const stream = new Blob([entry.packed]).stream().pipeThrough(new DecompressionStream("deflate-raw"));
    out.set(name, new Uint8Array(await new Response(stream).arrayBuffer()));
  }
  return out;
}

const parseXml = (bytes) => new DOMParser().parseFromString(new TextDecoder().decode(bytes), "application/xml");

async function extractPptx(bytes, name) {
  const A = "http://schemas.openxmlformats.org/drawingml/2006/main";
  const P = "http://schemas.openxmlformats.org/presentationml/2006/main";
  const R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships";
  const P14 = "http://schemas.microsoft.com/office/powerpoint/2010/main";
  const files = await readZip(bytes);
  if (!files.has("ppt/presentation.xml")) throw new Error("这个文件不是 PPTX（里面没有 ppt/presentation.xml）");
  const slideNames = [...files.keys()].filter((n) => /^ppt\/slides\/slide\d+\.xml$/.test(n)).sort((a, b) => Number(a.match(/(\d+)\.xml$/)[1]) - Number(b.match(/(\d+)\.xml$/)[1]));
  const pages = [];
  for (const [i, slideName] of slideNames.entries()) {
    const root = parseXml(files.get(slideName));
    const text = (el, tag) => [...el.getElementsByTagNameNS(A, tag)].map((t) => t.textContent || "").join("");
    let title = "", body = [], first = "";
    for (const sp of root.getElementsByTagNameNS(P, "sp")) {
      const paras = [...sp.getElementsByTagNameNS(A, "p")].map((para) => clean(text(para, "t"))).filter(Boolean);
      if (!paras.length) continue;
      if (!first) first = paras[0];
      const ph = sp.getElementsByTagNameNS(P, "ph")[0];
      const kind = ph ? ph.getAttribute("type") : null;
      if ((kind === "title" || kind === "ctrTitle") && !title) { title = cut(paras[0], MAX_TITLE); body = body.concat(paras.slice(1)); }
      else if (ph && kind === null && !title && len(paras[0]) <= MAX_TITLE) { title = cut(paras[0], MAX_TITLE); body = body.concat(paras.slice(1)); }   // 旧式版式里不带类型的占位符就是标题
      else body = body.concat(paras);
    }
    if (!title && len(first) <= MAX_TITLE) { title = first; body = body.filter((x) => x !== first); }
    pages.push({ n: i + 1, title, lines: body });
  }
  // 新版 PPT 的“分节”；没有就当空
  let toc = [];
  try {
    const rels = parseXml(files.get("ppt/_rels/presentation.xml.rels"));
    const byRid = new Map([...rels.getElementsByTagNameNS("http://schemas.openxmlformats.org/package/2006/relationships", "Relationship")]
      .map((r) => [r.getAttribute("Id"), r.getAttribute("Target") || ""]));
    const pres = parseXml(files.get("ppt/presentation.xml"));
    const basename = (target) => target.slice(target.lastIndexOf("/") + 1).toLowerCase();
    const order = [...pres.getElementsByTagNameNS(P, "sldId")].map((s) => basename(byRid.get(s.getAttribute(R + "id")) || ""));
    const indexOf = new Map(order.map((n, i) => [n, i + 1]).filter(([n]) => n));
    const sections = [...pres.getElementsByTagNameNS(P14, "section")];
    for (const sec of sections) {
      const nameEl = [...sec.children].find((c) => c.namespaceURI === P14 && c.localName === "name");
      const nums = [...sec.getElementsByTagNameNS(P14, "sldId")].map((s) => indexOf.get(basename(byRid.get(s.getAttribute(R + "id")) || ""))).filter(Boolean);
      if (nameEl && clean(nameEl.textContent || "") && nums.length) toc.push([1, cut(clean(nameEl.textContent), MAX_TITLE), Math.min(...nums)]);
    }
    toc.sort((a, b) => a[2] - b[2]);
  } catch (e) { toc = []; }
  return { kind: "pptx", title: cut(stem(name), 60), pages, bytes, toc, dividers: new Set() };
}

/** 这一段是不是标题、是几级：先看样式（heading 1、标题 1），没有样式就看“加粗的大字”或编号（一、3.1、第X章）。 */
function docxHeading(W, para, text) {
  const first = (tag) => para.getElementsByTagNameNS(W, tag)[0];
  const val = (el) => (el ? el.getAttribute(W + "val") || "" : "");
  const sid = val(first("pStyle"));
  const m = sid.match(/^(?:heading\s*([1-9])|标题\s*([1-9]))$/i);
  if (m) return Number(m[1] || m[2]);
  if (["1", "2", "3"].includes(sid) && len(text) <= MAX_TITLE) return Number(sid);   // 中文版 Word 的样式编号
  if (len(text) > MAX_TITLE + 6) return 0;
  const sizes = [...para.getElementsByTagNameNS(W, "sz")].map((v) => val(v)).filter((v) => /^\d+$/.test(v)).map(Number);
  const bold = [...para.getElementsByTagNameNS(W, "r")].filter((r) => r.getElementsByTagNameNS(W, "b").length
    && [...r.getElementsByTagNameNS(W, "t")].map((t) => t.textContent || "").join("").trim()).length;
  let numbered = /^(第[一二三四五六七八九十\d]+[章节讲部]|[一二三四五六七八九十]+、)/.test(text) ? 1 : (/^\d+\.\d+/.test(text) ? 2 : 0);
  const biggest = sizes.length ? Math.max(...sizes) : 0;
  if (bold && (biggest >= 26 || numbered)) return numbered || (biggest >= 30 ? 1 : 2);
  return 0;
}

async function extractDocx(bytes, name) {
  const W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main";
  const files = await readZip(bytes);
  if (!files.has("word/document.xml")) throw new Error("这个文件不是 Word 文档（.docx）。旧版 .doc 请先另存为 .docx");
  const root = parseXml(files.get("word/document.xml"));
  const toc = [];
  const chunks = [];
  let title = "", lines = [], used = 0, lastHeading = "";
  const flush = () => {
    if (lines.length || title) chunks.push({ n: chunks.length + 1, title: title || "（无标题）", lines });
    title = ""; lines = []; used = 0;
  };
  for (const para of root.getElementsByTagNameNS(W, "p")) {
    const text = clean([...para.getElementsByTagNameNS(W, "t")].map((t) => t.textContent || "").join(""));
    if (!text) continue;
    const level = docxHeading(W, para, text);
    if (level) {
      flush();
      title = cut(text, MAX_TITLE);
      lastHeading = title;
      toc.push([Math.min(level, 3), title, chunks.length + 1]);
    } else if (!title) title = cut(text, MAX_TITLE);
    else {
      if (used >= 500) { flush(); title = `${lastHeading}（续）`; }
      lines.push(text);
      used += len(text);
    }
  }
  flush();
  return { kind: "docx", title: cut(stem(name), 60), pages: chunks, bytes, toc, dividers: new Set() };
}

/** 上传的课件文件 → 课程包。格式按扩展名判断。返回 {package, warnings, deck}。 */
export async function buildFromFile(file, options = {}, onProgress = () => {}) {
  const ext = (file.name.match(/\.([^.]+)$/) || [, ""])[1].toLowerCase();
  if (!["pdf", "pptx", "docx"].includes(ext)) throw new Error("只支持 PDF、PPTX（.pptx）、Word（.docx）。旧版 .ppt 和 .doc 请先另存为新格式");
  const bytes = new Uint8Array(await file.arrayBuffer());
  const deck = ext === "pdf" ? await extractPdf(bytes, file.name, onProgress) : ext === "pptx" ? await extractPptx(bytes, file.name) : await extractDocx(bytes, file.name);
  const built = await buildPackage(deck, { ...options, filename: file.name });
  built.warnings.push(...(deck.warnings || []));
  return { ...built, deck };
}
