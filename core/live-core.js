// 实时整理的核心：找候选节点、拼材料、应用大脑的指令、课件页定位、攒够一段话就叫一次大脑。
// 和 app/live.py 的 LiveSession（去掉识别和线程）对应；识别由外面喂进来，大脑是 brain.js 里的任何一档。
// 不操作页面：只产生和本地助手一样格式的事件（sentence / instruction / slide / status / brain_error / end），页面照常显示。
// 和 Python 版的对照测试见 tests-js/live-core.test.mjs 和 tools/js_live_parity.py。

import { ASIDE_ID, UNCLEAR_ID, compactContext, normalize } from "./brain.js";
import { pagesOf } from "./course.js";
import { slideAsDict, SlideLocator } from "./slide_locator.js";
import { splitSentences } from "./segmenter.js";
import { TermCorrector } from "./term_corrector.js";

export const MIN_CHARS_FOR_BRAIN = 160; // 攒够这么多字就叫一次大脑（约 40 秒的话；看得多一点，判断才准）
export const MAX_WAIT_FOR_BRAIN = 12.0;  // 或者离这一段第一句出来超过这么多秒（老师停下来不说了，就别再等）
export const MIN_BRAIN_CHARS = 25;   // 停下来时攒下的话不到这么多字，就不打扰大脑了（太短它只能猜），只按内容定位课件页
export const ASIDE_TITLE = "课堂插话";
export const MAX_ADDS_PER_INSTRUCTION = 1; // 一段话最多记一个新节点：记得太多会把大纲撑乱，模型作答也更慢
const TICK_MS = 500;

const round2 = (x) => Math.round(x * 100) / 100;

/** 一个节点对应的课件页：自己没有就沿父链往上找。 */
export function pagesOfNode(nodes, nid) {
  let cur = nid;
  const seen = new Set();
  while (cur && !seen.has(cur)) {
    seen.add(cur);
    const node = nodes.get(cur);
    if (!node) return null;
    if (node.pages && node.pages.length) return [...node.pages];
    cur = node.parent ?? null;
  }
  return null;
}

/** 标题里的字在老师说的话里按顺序连着出现了多少（0 到 1）。括号里的英文别名单独算，取较高的一个。 */
export function titleOverlap(title, text) {
  const grams = (part) => {
    const chars = [...part].filter((ch) => /[\p{L}\p{N}]/u.test(ch));
    return chars.length > 1 ? chars.slice(0, -1).map((_, i) => chars[i] + chars[i + 1]) : chars.join("");
  };
  const variants = [title].concat([...title.matchAll(/[（(]([^）)]+)[）)]/g)].map((m) => m[1]));
  let best = 0.0;
  for (const variant of variants) {
    const g = grams(variant);
    if (!g.length) continue;
    let hit = 0;
    for (const x of g) if (text.includes(x)) hit++;
    if (hit >= 2) best = Math.max(best, hit / g.length);
  }
  return best;
}

// 按这段话里出现的词，从课件里找出最相关的几个节点，作为给大脑的候选。
// 小模型只看短标题很难判断一段话属于哪一节，但课件每页都备了关键词和口语常用词，
// 直接拿它们在老师的话里找，又快又稳。候选只来自课件和这段话本身，不依赖大脑上一次的判断。
export function findCandidates(nodes, pages, text, limit = 6) {
  const pageScores = new Map();
  for (const [num, page] of pages) {
    const hard = (page.keywords || []).filter((kw) => text.includes(kw));
    const soft = (page.soft || []).filter((kw) => text.includes(kw) && !hard.includes(kw));
    const score = hard.reduce((s, kw) => s + (kw.length >= 3 ? 2.0 : 1.0), 0) + soft.length;
    if (score) pageScores.set(num, { score, hits: hard.concat(soft) });
  }
  const scored = [];
  for (const [nid, node] of nodes) {
    if (node.source !== "slide") continue;
    const nodePages = pagesOfNode(nodes, nid);
    if (!nodePages) continue;
    let best = nodePages[0];
    for (let p = nodePages[0]; p <= nodePages[nodePages.length - 1]; p++) {
      if ((pageScores.get(p)?.score || 0.0) > (pageScores.get(best)?.score || 0.0)) best = p;
    }
    let { score, hits } = pageScores.get(best) || { score: 0.0, hits: [] };
    // 老师直接说出这一节的标题（“课程位置与算法的地图”对“课程位置与算法地图”），是最可靠的线索
    const ratio = titleOverlap(node.title, text);
    if (ratio >= 0.5) {
      score = score + 3.0 + ratio;
      hits = hits.concat([`标题：${node.title}`]);
    }
    if (score > 0) scored.push({ score, nid, hits });
  }
  if (!scored.length) return [];
  scored.sort((a, b) => (b.score - a.score) || (a.nid < b.nid ? -1 : a.nid > b.nid ? 1 : 0));
  const top = scored[0].score;
  return scored.filter((x) => x.score >= Math.max(1.0, top * 0.5)).slice(0, limit).map((x) => ({ id: x.nid, title: nodes.get(x.nid).title, hits: x.hits.slice(0, 6) }));
}

// 组装发给大脑的材料。顺序是有讲究的：整节课都不变的内容排在前面，每次都变的内容排在最后
// （本地模型会缓存已经读过的开头部分）。所以不要往前面的部分放会变的东西（比如节点状态）。
export function buildContext(course, nodes, previous, recentRelations, alreadyShownTerms, slide, possibleMishearings, newSentences) {
  const outline = [];
  const added = [];
  for (const [nid, n] of nodes) {
    if (n.source === "slide") outline.push({ id: nid, title: n.title, parent: n.parent ?? null, explain: (n.explain || "").slice(0, 70) });
    else added.push({ id: nid, title: n.title, parent: n.parent ?? null });
  }
  const glossary = [];
  for (const [tid, term] of course.terms) glossary.push({ id: tid, zh: term.zh, en: term.en ?? "" });
  const text = newSentences.map((s) => s.text).join("");
  const titles = {};
  for (const [nid, n] of nodes) titles[nid] = [n.parent ?? null, String(n.title ?? "")];
  return {
    // ---- 整节课不变 ----
    course_title: course.title,
    outline,
    glossary,
    // ---- 每次都会变 ----
    // 这几个列表每节课会越积越长，所以只留最近的一部分
    nodes_added_in_class: added.slice(-12),
    previous_node: previous,
    slide,
    candidates: findCandidates(nodes, course.pages, text),
    recent_relations: recentRelations,
    possible_mishearings: possibleMishearings,
    already_shown_terms: alreadyShownTerms,
    new_sentences: newSentences,
    // 这两项只用于本地校验，不会发给模型
    known_nodes: [...nodes.keys()].concat(nodes.has(ASIDE_ID) ? [] : [ASIDE_ID]),
    titles,
    known_terms: [...course.terms.keys()],
  };
}

export class LiveOrganizer {
  /**
   * @param course  makeCourse() 的结果
   * @param brain   brain.js 里的大脑（makeBrain / loadWebBrain 的结果）
   * @param {{ id?: string, emit?: (event: object) => void }} options  emit 收到每个事件（不传就只存在 this.events 里）
   */
  constructor(course, brain, options = {}) {
    this.id = options.id || "live";
    this.course = course;
    this.brain = brain;
    this.onEmit = options.emit || null;
    this.corrector = new TermCorrector([...course.terms.values()], ["safe"]);
    this.hintCorrector = new TermCorrector([...course.terms.values()], ["context"]);
    this.locator = new SlideLocator(course.pages);
    this.events = [];
    this.pending = [];
    this.pendingSince = null;
    this.sentenceCounter = 0;
    this.relations = [];
    this.prevPage = null;
    this.slideSource = null; // 上一次定位是按内容（content）还是推断（inferred）
    this.status = "listening";
    this.startedAt = Date.now();
    this.audioSeconds = 0; // 由识别那一层随时报上来（录了多少秒）
    this.stats = { utterances: 0, asr_ms: 0, brain_calls: 0, brain_ok: 0, brain_ms: 0 };
    this.running = false;
    this.thinking = false;
    this.timer = null;
    this.nodes = new Map();
    for (const [nid, n] of course.nodes) {
      this.nodes.set(nid, { title: n.title, parent: n.parent ?? null, source: "slide", pages: n.pages ?? null, status: "upcoming", explain: n.explain ?? "" });
    }
    this.current = null;
  }

  emit(event) {
    event.t = round2((Date.now() - this.startedAt) / 1000);
    this.events.push(event);
    if (this.onEmit) this.onEmit(event);
    return event;
  }

  start() {
    this.running = true;
    this.startedAt = Date.now();
    this.emit({ type: "status", status: "listening", message: "正在听…" });
    this.timer = setInterval(() => this.tick(), TICK_MS);
  }

  async stop() {
    if (!this.running) return this.snapshot();
    this.running = false;
    if (this.timer) clearInterval(this.timer);
    // 等正在整理的那一批结束
    while (this.thinking) await new Promise((ok) => setTimeout(ok, 100));
    const summary = this.snapshot();
    this.emit({ type: "end", summary });
    return summary;
  }

  snapshot() {
    let sentences = 0, instructions = 0, added = 0;
    for (const e of this.events) {
      if (e.type === "sentence") sentences++;
      else if (e.type === "instruction") instructions++;
    }
    for (const n of this.nodes.values()) if (n.source === "speech") added++;
    return { session_id: this.id, running: this.running, audio_seconds: round2(this.audioSeconds), sentences, instructions,
      nodes_added: added, brain_engine: this.brain.name, asr_engine: this.asrName || "browser", ...this.stats };
  }

  // 识别出一句话的结果（found：[{text, start, end}]，和识别引擎的输出一致），切成句子、纠正术语、记下、通知页面。
  pushUtterance(found, tStart, dur, asrMs) {
    const rows = [];
    for (const seg of found) {
      const pieces = splitSentences(seg.text);
      const total = pieces.reduce((s, p) => s + p.length, 0) || 1;
      let cursor = tStart + (seg.start || 0);
      const span = Math.max(0.2, (seg.end || 0) - (seg.start || 0));
      for (const p of pieces) {
        rows.push({ raw: p, ts: cursor, te: cursor + (span * p.length) / total });
        cursor += (span * p.length) / total;
      }
    }
    if (!rows.length) return [];
    const out = [];
    for (const { raw, ts, te } of rows) {
      const { text, changes } = this.corrector.correct(raw);
      const sent = { idx: this.sentenceCounter++, t_start: round2(ts), t_end: round2(te), raw,
        parts: TermCorrector.toParts(raw, changes), changes: changes.map((c) => ({ from: c.wrong, to: c.right, term: c.term_id })), text };
      this.pending.push(sent);
      if (this.pendingSince === null) this.pendingSince = Date.now();
      out.push(sent);
      this.emit({ type: "sentence", idx: sent.idx, t_start: sent.t_start, t_end: sent.t_end, raw, parts: sent.parts, changes: sent.changes,
        asr_ms: asrMs, utterance_seconds: round2(dur) });
    }
    this.stats.utterances++;
    this.stats.asr_ms += asrMs;
    return out;
  }

  tick() {
    if (!this.running || this.thinking || !this.pending.length) return;
    const chars = this.pending.reduce((s, x) => s + x.raw.length, 0);
    const waited = (Date.now() - this.pendingSince) / 1000;
    if (chars < MIN_CHARS_FOR_BRAIN && waited < MAX_WAIT_FOR_BRAIN) return;
    if (chars < MIN_BRAIN_CHARS) { this.locateOnly(this.takeBatch()); return; }   // 太短：只定位课件页，不让大脑去猜
    this.run(this.takeBatch());
  }

  /** 现在攒够一批了吗？只按字数判断（不计时）。回放和测试里用；上课时由 tick 按字数和时间一起判断。 */
  readyBatch() {
    if (!this.pending.length) return null;
    return this.pending.reduce((s, x) => s + x.raw.length, 0) >= MIN_CHARS_FOR_BRAIN ? this.takeBatch() : null;
  }

  takeBatch() {
    const batch = this.pending;
    this.pending = [];
    this.pendingSince = null;
    return batch;
  }

  async run(batch) {
    this.thinking = true;
    try {
      if (this.brain.name === "none") {
        this.locateOnly(batch);
        return;
      }
      this.status = "thinking";
      this.emit({ type: "status", status: "thinking", message: "大脑正在整理…" });
      let entry = null, stats = { error: "" };
      const context = this.context(batch);
      const t0 = Date.now();
      try {
        [entry, stats] = await this.brain.think(context);
      } catch (exc) {
        stats = { error: `大脑出错：${(exc && exc.message) || exc}` };
      }
      const usedMs = Date.now() - t0;
      this.stats.brain_calls++;
      this.stats.brain_ms += usedMs;
      if (entry === null) {
        this.status = "listening";
        this.emit({ type: "brain_error", message: (stats && stats.error) || "大脑没有给出结果", ms: usedMs });
        this.emit({ type: "status", status: "listening", message: "正在听…" });
        // 大脑没整理出来（多半是这一段太短，只有几个字）：至少按内容把课件页定位出来，页面不会完全没反应
        try { this.locateOnly(batch); } catch (e) { /* 定位不了就算了 */ }
        return;
      }
      this.apply(entry, batch, usedMs, stats || {});
      this.status = "listening";
      this.emit({ type: "status", status: "listening", message: "正在听…" });
    } finally {
      this.thinking = false;
    }
  }

  /** 课中刷新后接回来：把之前发生过的指令重新应用到状态上（不开发件，页面自己重放）。 */
  restore(events) {
    for (const e of events) {
      const ins = e && e.instruction;
      if (!ins) continue;
      this.events.push({ type: "instruction", instruction: ins, s: e.s || null, slide: e.slide || null });
      for (const n of ins.add || []) {
        this.nodes.set(n.id, { title: n.title, parent: n.parent ?? null, source: "speech", pages: null, status: "new", explain: n.explain || "" });
      }
      if (ins.at && this.nodes.has(ins.at)) {
        if (this.current && this.current !== ins.at) this.nodes.get(this.current).status = "done";
        this.nodes.get(ins.at).status = "current";
        this.current = ins.at;
      }
      this.relations.push(...(ins.relations || []));
      this.stats.brain_ok++;
    }
  }

  // 攒够一批但大脑不可用（或还没装好）时，至少把课件页定位出来。
  locateOnly(batch) {
    const text = batch.map((s) => s.text).join("");
    const match = this.locator.locate(text, this.prevPage);
    if (match) [this.prevPage, this.slideSource] = [match.page, match.source];
    this.emit({ type: "slide", slide: slideAsDict(match), s: [batch[0].idx, batch[batch.length - 1].idx] });
  }

  context(batch) {
    const relations = this.relations.slice(-3).map((r) => r.text);
    const seen = new Set();
    for (const e of this.events) if (e.type === "instruction") for (const term of e.instruction.terms) seen.add(term);
    let slide = null;
    // 只把“按内容匹配到”的课件页告诉大脑。推断出来的页本来就是按大脑自己的判断推出来的，再喂回去会让它越推越偏。
    if (this.prevPage !== null && this.slideSource === "content" && this.course.pages.has(this.prevPage)) {
      const page = this.course.pages.get(this.prevPage);
      slide = { page: page.n, title: page.title, points: page.points };
    }
    const previous = this.current ? { id: this.current, title: this.nodes.get(this.current).title } : null;
    const text = batch.map((s) => s.text).join("");
    const hints = this.hintCorrector.correct(text).changes.map((m) => ({ wrong: m.wrong, 可能是: m.right }));
    return buildContext(this.course, this.nodes, previous, relations, [...seen].sort(), slide, hints, batch.map((s) => ({ n: s.idx, text: s.text })));
  }

  apply(entry, batch, usedMs, stats) {
    const instruction = normalize(entry);
    if (instruction.at === UNCLEAR_ID) {
      // 大脑判断这段话听不出内容：不猜位置、不新增节点，只告诉页面
      this.stats.brain_ok++;
      this.emit({ type: "unclear", s: [batch[0].idx, batch[batch.length - 1].idx], ms: usedMs });
      return;
    }
    const usesAside = instruction.at === ASIDE_ID || instruction.add.some((n) => n.parent === ASIDE_ID);
    if (usesAside && !this.nodes.has(ASIDE_ID)) {
      // 第一次用到“课堂插话”：先把它建出来，并放在本条指令的新增列表最前面，页面会按顺序创建
      this.nodes.set(ASIDE_ID, { title: ASIDE_TITLE, parent: null, source: "speech", pages: null, status: "new" });
      instruction.add.unshift({ id: ASIDE_ID, parent: null, title: ASIDE_TITLE, explain: "" });
    }
    // 规则里说了每段最多新增 1 个，但小模型不一定听；这里兜底：多出来的丢掉，如果高亮的正好是被丢掉的那个，就改成高亮它的父节点
    const kept = [], dropped = [];
    for (const n of instruction.add) {
      const regular = kept.filter((k) => k.id !== ASIDE_ID).length;
      if (n.id === ASIDE_ID || regular < MAX_ADDS_PER_INSTRUCTION) kept.push(n);
      else dropped.push(n);
    }
    instruction.add = kept;
    if (dropped.some((n) => n.id === instruction.at)) {
      const parent = dropped.find((n) => n.id === instruction.at).parent;
      const known = new Set([...this.nodes.keys(), ...kept.map((k) => k.id)]);
      instruction.at = known.has(parent) ? parent : (this.current || instruction.at);
    }
    for (const n of instruction.add) this.nodes.set(n.id, { title: n.title, parent: n.parent, source: "speech", pages: null, status: "new", explain: n.explain || "" });
    if (this.current && this.current !== instruction.at) this.nodes.get(this.current).status = "done";
    const target = this.nodes.get(instruction.at);
    if (target) {
      target.status = "current";
      this.current = instruction.at;
    }
    this.relations.push(...instruction.relations);
    const text = batch.map((s) => s.text).join("");
    const match = this.locator.locate(text, this.prevPage, instruction.at ? pagesOfNode(this.nodes, instruction.at) : null);
    if (match) [this.prevPage, this.slideSource] = [match.page, match.source];
    this.stats.brain_ok++;
    const record = { type: "instruction", s: [batch[0].idx, batch[batch.length - 1].idx], slide: slideAsDict(match), instruction,
      brain_ms: usedMs, attempts: stats.attempts ?? null, audio_time: batch[batch.length - 1].t_end };
    this.emit(record);
  }
}

export { compactContext };
