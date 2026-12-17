// 实时整理核心（web/core/live-core.js）的测试：分句、术语纠正、课件定位、候选节点、攒批、没有大脑、大脑出错。
// 课件定位的用例和 tests/test_slide_locator.py 相同；和 Python 版的逐项对照见 tools/js_live_parity.py。
// 用法：node --test tests-js/live-core.test.mjs
import assert from "node:assert/strict";
import { test } from "node:test";
import { ASIDE_ID, Brain, ChatBrain } from "../web/core/brain.js";
import { makeCourse } from "../web/core/course.js";
import { LiveOrganizer, MAX_ADDS_PER_INSTRUCTION, MIN_CHARS_FOR_BRAIN, buildContext, findCandidates, titleOverlap } from "../web/core/live-core.js";
import { SlideLocator } from "../web/core/slide_locator.js";
import { splitSentences } from "../web/core/segmenter.js";
import { TermCorrector } from "../web/core/term_corrector.js";

const page = (n, keywords = [], soft = []) => ({ n, title: `第 ${n} 页`, keywords, soft, points: [] });
const PAGES = new Map([
  [10, page(10, ["树干", "树冠", "近似"], ["准确率", "经验"])],
  [11, page(11, ["训练阶段", "测试阶段", "参数", "最优解"], ["训练", "流程", "标签"])],
  [12, page(12, ["风险评估", "垃圾邮件", "肿瘤"], ["保险", "邮件", "年龄"])],
  [13, page(13, ["朴素贝叶斯", "决策树", "规则学习"], ["规则", "分类方法"])],
  [19, page(19, ["k 值"])],
  [20, page(20, ["优点", "缺点"])],
]);

const PACKAGE = {
  id: "t", title: "测试课程", slide_count: 20,
  outline: [
    { id: "sec-tree", title: "树的例子", pages: [10, 10], explain: "模型只是近似的例子。", children: [] },
    { id: "sec-flow", title: "分类的流程与应用", pages: [11, 12], explain: "训练和应用两个阶段。", children: [
      { id: "flow-train", title: "训练阶段", pages: [11, 11], explain: "", children: [] },
    ] },
    { id: "sec-k", title: "K 值的选择", pages: [19, 20], explain: "", children: [] },
  ],
  glossary: [
    { id: "knn", zh: "K 近邻", en: "k-nearest neighbors", gloss: "", pages: [19, 19],
      mishearings: [{ wrong: "K N N", to: "KNN", risk: "safe" }, { wrong: "近邻算法", risk: "context" }] },
    { id: "nb", zh: "朴素贝叶斯", en: "naive Bayes", gloss: "", pages: [13, 13],
      mishearings: [{ wrong: "朴素贝叶斯", risk: "safe" }] },
  ],
  pages: [...PAGES.values()],
};

test("分句：按句号切，长句按逗号切，短尾巴并回去", () => {
  // 期望值取自 Python 版 app/segmenter.py 的运行结果（短句并回上一句）
  assert.deepEqual(splitSentences("你好。这是第二句！第三句呢？"), ["你好。这是第二句！第三句呢？"]);
  const long = "这是一句特别长的话，我们要把它拆开来看看拆得对不对，因为老师说话往往一口气讲很长，中间只有逗号，没有句号，所以需要按逗号再切一切，每片至少攒够三十个字。";
  const pieces = splitSentences(long);
  assert.equal(pieces.join(""), long);
  assert.ok(pieces.slice(0, -1).every((p) => p.length >= 30), pieces);
  assert.deepEqual(splitSentences("老师继续讲课。"), ["老师继续讲课。"]);
  assert.equal(splitSentences("  ").length, 0);
});

test("术语纠正：safe 直接替换，context 不替换只记录", () => {
  const safe = new TermCorrector(PACKAGE.glossary, ["safe"]);
  const r = safe.correct("这里说的 K N N 就是 K 近邻算法");
  assert.equal(r.text, "这里说的 KNN 就是 K 近邻算法");
  assert.deepEqual(r.changes.map((c) => [c.wrong, c.right, c.term_id]), [["K N N", "KNN", "knn"]]);
  const ctx = new TermCorrector(PACKAGE.glossary, ["context"]);
  const h = ctx.correct("这里说的 K N N 就是 K 近邻算法");
  assert.equal(h.text, "这里说的 K N N 就是 K KNN", "这一档的结果只用来提示大脑，不会显示到页面上");
  assert.deepEqual(h.changes.map((c) => c.wrong), ["近邻算法"]);
  assert.deepEqual(TermCorrector.toParts("这里说的 K N N 就是 K 近邻算法", r.changes),
    [{ t: "这里说的 ", fix: null }, { t: "KNN", fix: "K N N" }, { t: " 就是 K 近邻算法", fix: null }]);
  assert.deepEqual(TermCorrector.toParts("没有术语", []), [{ t: "没有术语", fix: null }]);
});

test("课件定位：和 Python 版同一批用例", () => {
  const loc = new SlideLocator(PAGES);
  let m = loc.locate("我们先看训练阶段，再看测试阶段，参数怎么选");
  assert.equal(m.page, 11); assert.equal(m.source, "content");
  m = loc.locate("然后讲一个例子", 12, [11, 12]);
  assert.equal(m.page, 12); assert.equal(m.source, "inferred"); assert.deepEqual(m.hits, []);
  m = loc.locate("这个流程里训练的时候要注意标签", null, [11, 12]);
  assert.equal(m.page, 11); assert.equal(m.source, "inferred"); assert.deepEqual(m.hits, ["训练", "流程", "标签"]);
  assert.equal(loc.locate("讲讲训练", null, [11, 12]), null);
  m = loc.locate("这个流程里训练的时候要注意标签", null, [12, 13]);
  assert.equal(m.page, 12); assert.equal(m.source, "inferred"); assert.deepEqual(m.hits, []);
  m = loc.locate("随便说点什么", null, [19, 20]);
  assert.equal(m.page, 19); assert.equal(m.source, "inferred");
  assert.equal(loc.locate("随便说点什么", null, [19, 23]), null);
  assert.equal(loc.locate("随便说点什么", null, null), null);
  m = loc.locate("朴素贝叶斯和决策树和规则学习", null, [11, 12]);
  assert.equal(m.page, 13); assert.equal(m.source, "content");
});

test("候选节点：按关键词找，老师说出标题加权", () => {
  const course = makeCourse(PACKAGE);
  const nodes = new LiveOrganizer(course, new Brain()).nodes;
  let c = findCandidates(nodes, course.pages, "我们先看训练阶段，参数怎么选，再看测试阶段");
  assert.equal(c[0].id, "flow-train");
  assert.ok(c[0].hits.includes("训练阶段"), c[0]);
  c = findCandidates(nodes, course.pages, "这个树的例子里面讲的是近似");
  assert.equal(c[0].id, "sec-tree");
  assert.ok(c[0].hits.some((h) => h.startsWith("标题：")), c[0]);
  assert.equal(titleOverlap("树的例子（Tree）", "这个树的例子"), 3 / 7);
  assert.equal(titleOverlap("树的例子", "这个树的例子"), 1);
  assert.equal(titleOverlap("树的例子", "随便说点什么"), 0);
  assert.equal(findCandidates(nodes, course.pages, "随便说点什么").length, 0);
  // 课上新增的节点没有页码，不进候选；挂在大纲节点下的可以顺着父节点找到页码，但 source 是 speech，仍不进
  nodes.set("pt-1", { title: "课上新增", parent: "sec-flow", source: "speech", pages: null });
  assert.ok(!findCandidates(nodes, course.pages, "树的例子里面的近似训练阶段").some((x) => x.id === "pt-1"));
});

test("攒批：够字数才成一批，切句、纠正、发句子事件", async () => {
  const course = makeCourse(PACKAGE);
  const org = new LiveOrganizer(course, new Brain());
  assert.equal(org.readyBatch(), null);
  const text = "K N N 是一种分类方法。它很好用。";
  org.pushUtterance([{ text, start: 0, end: 2 }], 0, 2, 10);
  assert.equal(org.pending.length, 1, "两句都太短，并成一句");
  assert.equal(org.pending[0].text, "KNN 是一种分类方法。它很好用。");
  assert.deepEqual(org.pending[0].parts, [{ t: "KNN", fix: "K N N" }, { t: " 是一种分类方法。它很好用。", fix: null }]);
  assert.deepEqual(org.events.filter((e) => e.type === "sentence").map((e) => [e.idx, e.raw]), [[0, "K N N 是一种分类方法。它很好用。"]]);
  assert.equal(org.stats.utterances, 1);
  assert.equal(org.readyBatch(), null, "不够字数不成批");
  const filler = "老师继续讲课。".repeat(25);
  org.pushUtterance([{ text: filler, start: 2, end: 20 }], 2, 18, 5);
  const batch = org.readyBatch();
  assert.ok(batch);
  assert.ok(batch.reduce((s, x) => s + x.raw.length, 0) >= MIN_CHARS_FOR_BRAIN);
  assert.equal(org.pending.length, 0);
  assert.equal(org.readyBatch(), null);
});

test("材料：键的顺序和内容；整节课不变的在前，每次变的在后", () => {
  const course = makeCourse(PACKAGE);
  const org = new LiveOrganizer(course, new Brain());
  const ctx = buildContext(course, org.nodes, null, [], [], null, [{ wrong: "近邻算法", 可能是: "KNN" }], [{ n: 0, text: "讲讲 k 值怎么选" }]);
  assert.deepEqual(Object.keys(ctx), ["course_title", "outline", "glossary", "nodes_added_in_class", "previous_node", "slide",
    "candidates", "recent_relations", "possible_mishearings", "already_shown_terms", "new_sentences", "known_nodes", "titles", "known_terms"]);
  assert.deepEqual(ctx.outline.map((n) => n.id), ["sec-tree", "sec-flow", "flow-train", "sec-k"]);
  assert.equal(ctx.outline[0].parent, null);
  assert.equal(ctx.outline[1].explain, "训练和应用两个阶段。");
  assert.equal(ctx.candidates[0].id, "sec-k");
  assert.ok(ctx.known_nodes.includes(ASIDE_ID));
});

test("没有大脑：只定位课件页，不发指令，不改状态", async () => {
  const course = makeCourse(PACKAGE);
  const org = new LiveOrganizer(course, new Brain());
  const batch = [{ idx: 0, text: "我们先看训练阶段，再看测试阶段，参数怎么选", t_start: 0, t_end: 2 }];
  await org.run(batch);
  const types = org.events.map((e) => e.type);
  assert.deepEqual(types, ["slide"]);
  assert.equal(org.events[0].slide.page, 11);
  assert.equal(org.events[0].slide.source, "content");
  assert.equal(org.status, "listening");
  assert.equal(org.stats.brain_calls, 0);
  assert.deepEqual(org.snapshot().brain_engine, "none");
});

class Echo extends ChatBrain {
  constructor(replies) { super(); this.replies = replies; this.asked = []; }
  async _chat(messages) { this.asked.push(messages); return [this.replies.shift(), {}]; }
}

test("有大脑：应用指令、发事件、当前节点与关系链更新", async () => {
  const course = makeCourse(PACKAGE);
  const brain = new Echo(['{"s":[0,0],"at":"flow-train","point":"先用带标签的数据训练。","add":[],"terms":["knn"],"relations":[{"kind":"cause","text":"训练 → 模型"}]}']);
  const org = new LiveOrganizer(course, brain);
  const batch = [{ idx: 0, text: "K 近邻算法先用带标签的数据训练", t_start: 0, t_end: 2 }];
  await org.run(batch);
  const types = org.events.map((e) => e.type);
  assert.deepEqual(types, ["status", "instruction", "status"]);
  const ins = org.events[1];
  assert.equal(ins.s[0], 0);
  assert.equal(ins.instruction.at, "flow-train");
  assert.deepEqual(ins.instruction.terms, ["knn"]);
  assert.equal(org.current, "flow-train");
  assert.equal(org.nodes.get("flow-train").status, "current");
  assert.equal(org.events[1].slide.page, 11);
  assert.equal(org.stats.brain_ok, 1);
  assert.deepEqual(org.relations, [{ kind: "cause", text: "训练 → 模型" }]);
  // 发给模型的材料不含本地校验用的三项
  const sent = JSON.parse(brain.asked[0].at(-1).content);
  assert.ok(!("known_nodes" in sent) && !("titles" in sent) && !("known_terms" in sent));
});

test("兜底：一段话最多新增 1 个节点；“课堂插话”第一次用到时先建出来", async () => {
  const course = makeCourse(PACKAGE);
  const reply = JSON.stringify({ s: [0, 0], at: "n1", point: "插一句。", add: [
    { id: "n1", parent: ASIDE_ID, title: "第一个" }, { id: "n2", parent: "sec-flow", title: "多出来的" }], terms: [], relations: [] });
  const org = new LiveOrganizer(course, new Echo([reply]));
  await org.run([{ idx: 0, text: "老师讲了一段话", t_start: 0, t_end: 2 }]);
  const ins = org.events.find((e) => e.type === "instruction");
  assert.deepEqual(ins.instruction.add.map((n) => n.id), [ASIDE_ID, "n1"]);
  assert.ok(org.nodes.has(ASIDE_ID) && org.nodes.has("n1") && !org.nodes.has("n2"));
  assert.equal(ins.instruction.add.filter((n) => n.id !== ASIDE_ID).length, MAX_ADDS_PER_INSTRUCTION);
  assert.equal(ins.instruction.at, "n1");
});

test("大脑出错不崩：发 brain_error，仍然定位课件页，下一批照常", async () => {
  const course = makeCourse(PACKAGE);
  const brain = new Echo([]);
  brain._chat = async () => { throw new Error("连不上"); };
  const org = new LiveOrganizer(course, brain);
  brain.name = "ollama";
  await org.run([{ idx: 0, text: "老师讲了一段话", t_start: 0, t_end: 2 }]);
  assert.deepEqual(org.events.map((e) => e.type), ["status", "brain_error", "status", "slide"]);
  assert.match(org.events[1].message, /连不上/);
  assert.equal(org.status, "listening");
  assert.equal(org.thinking, false);
  assert.equal(org.stats.brain_ok, 0);
  brain._chat = async () => ['{"s":[0,0],"at":"sec-k","point":"K 值怎么选。","add":[],"terms":[],"relations":[]}', {}];
  await org.run([{ idx: 1, text: "K 值怎么选", t_start: 2, t_end: 4 }]);
  assert.equal(org.current, "sec-k");
  assert.equal(org.stats.brain_ok, 1);
  assert.equal(org.stats.brain_calls, 2);
  assert.equal(org.nodes.get("sec-k").status, "current");
});
