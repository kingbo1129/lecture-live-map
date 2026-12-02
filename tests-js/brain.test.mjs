// 浏览器版大脑规则的测试（Node 里跑）：和 tests/test_brain_cloud.py 用同一批用例，核对两边结果一致。
// 用法：node --test tests-js/brain.test.mjs
import assert from "node:assert/strict";
import http from "node:http";
import { test } from "node:test";
import {
  BRAINS, Brain, ChatBrain, CloudBrain, COMPACT_SYSTEM_PROMPT, JsonError, OllamaBrain, SYSTEM_PROMPT, WebBrain,
  compactContext, makeBrain, normalize, parseJsonObject, repairInstruction, validateInstruction,
} from "../web/core/brain.js";

const KNOWN = new Set(["sec-a", "aside", "old"]);
const TERMS = new Set(["knn", "svm"]);
const TITLES = { "sec-a": [null, "A 节"], old: ["sec-a", "模型状态"] };

test("修补：和 Python 版同一个用例，结果一致", () => {
  const r = repairInstruction({ s: [3, 3], at: "new-1", point: " 一句话 ",
    add: [{ id: "new-1", parent: "sec-a", title: "模型状态" },          // 已有同名节点：重复，去掉
      { id: "x", parent: "nope", title: "父节点不存在" },               // 去掉
      { id: "y", parent: "x", title: "挂在被去掉的节点下" },            // x 被去掉后 nope 也不存在，所以也去掉
      { id: "sec-a", parent: "aside", title: "换 id" },                // id 重复但不是重复节点：改名
      { parent: "aside", title: "没有 id" },                            // 没有 id：补一个
      "bad"],
    terms: ["knn", "经验", "svm", "probability model"],
    relations: [{ kind: "cause", text: " A → B " }, { kind: "weird", text: "x" }] }, KNOWN, TERMS, TITLES);
  assert.deepEqual(r.add.map((n) => ({ id: n.id, parent: n.parent, title: n.title })), [
    { id: "sec-a-2", parent: "aside", title: "换 id" }, { id: "pt-5", parent: "aside", title: "没有 id" }]);
  assert.equal(r.at, "old", "高亮的是重复的新增节点，应改成已有的那个节点");
  assert.deepEqual(r.terms, ["knn", "svm"]);
  assert.deepEqual(r.relations, [{ kind: "cause", text: "A → B" }]);
  assert.deepEqual(validateInstruction(r, KNOWN, TERMS), []);
  assert.deepEqual(normalize(r), { at: "old", point: "一句话", add: [
    { id: "sec-a-2", parent: "aside", title: "换 id", explain: "" }, { id: "pt-5", parent: "aside", title: "没有 id", explain: "" }],
    terms: ["knn", "svm"], relations: [{ kind: "cause", text: "A → B" }] });

  assert.deepEqual(validateInstruction({ at: "sec-a", point: "x", add: [], terms: [], relations: [] }, KNOWN, TERMS), []);
  const e2 = repairInstruction({ at: "ghost", point: "x", add: [] }, KNOWN, TERMS, TITLES);
  assert.ok(validateInstruction(e2, KNOWN, TERMS).some((x) => x.includes("高亮的节点不存在")));
  assert.ok(validateInstruction(repairInstruction({ at: "sec-a", add: [] }, KNOWN, TERMS), KNOWN, TERMS).some((x) => x.includes("缺少当前讲解点")));
  const r3 = repairInstruction({ at: "p1", point: "x", add: [{ id: "p1", parent: "sec-a", title: "父" }, { id: "c1", parent: "p1", title: "子" }] }, KNOWN, TERMS, TITLES);
  assert.deepEqual([r3.add.map((n) => n.id), r3.at], [["p1", "c1"], "p1"]);
  const r4 = repairInstruction({ at: "z", point: "x", add: [{ id: "z", parent: "nope", title: "没有父节点" }, { id: "w", parent: "z", title: "子" }] }, KNOWN, TERMS, TITLES);
  assert.deepEqual([r4.add, r4.at], [[], "z"]);
  const r5 = repairInstruction({ at: "n2", point: "x", add: [{ id: "n1", parent: "sec-a", title: "新要点" }, { id: "n2", parent: "sec-a", title: "新要点" }] }, KNOWN, TERMS, TITLES);
  assert.deepEqual([r5.add.map((n) => n.id), r5.at], [["n1"], "n1"]);
  assert.deepEqual(validateInstruction(r5, KNOWN, TERMS), []);
});

test("解析：容忍代码块和前后多出来的话", () => {
  assert.deepEqual(parseJsonObject('{"a": 1}'), { a: 1 });
  assert.deepEqual(parseJsonObject('好的，这是结果：\n```json\n{"a": 2}\n```'), { a: 2 });
  assert.throws(() => parseJsonObject("没有 JSON"), JsonError);
});

class Echo extends ChatBrain {
  constructor(replies) { super(); this.replies = [...replies]; this.turns = []; }
  async _chat(messages) { this.turns.push(messages.map((m) => m.content)); return [this.replies.shift(), {}]; }
}

test("回答里没有合法 JSON：不崩，重做一次；两次都不行才算失败", async () => {
  const ctx = { known_nodes: ["sec-a"], known_terms: [], new_sentences: [{ n: 1, text: "你好" }] };
  const good = JSON.stringify({ at: "sec-a", point: "x", add: [], terms: [], relations: [] });
  const b = new Echo(['让我想想：{"at": "sec-a", "poi', good]);
  const [entry, stats] = await b.think(ctx);
  assert.equal(entry.at, "sec-a");
  assert.equal(stats.attempts, 2);
  assert.equal(b.turns.length, 2);
  assert.ok(b.turns[1].at(-2).startsWith("让我想想") && b.turns[1].at(-1).startsWith("上面的输出里没有合法的 JSON"));
  const [e2, s2] = await new Echo(["没有 JSON", "还是没有"]).think(ctx);
  assert.equal(e2, null);
  assert.equal(s2.attempts, 2);
  assert.ok(s2.error.includes("不是合法 JSON"));
});

const GOOD = { s: [1, 1], chapter: "概述", at: "sec-intro", point: "测试", add: [], terms: [], relations: [] };
const SEEN = [];

function fakeProvider() {
  return new Promise((ok) => {
    const srv = http.createServer((req, res) => {
      const send = (code, obj) => {
        const body = JSON.stringify(obj);
        res.writeHead(code, { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(body) });
        res.end(body);
      };
      if (req.method === "GET") {
        if (req.headers.authorization !== "Bearer sk-good") return send(401, { error: { message: "Invalid API key" } });
        return send(200, { data: [{ id: "m-small" }, { id: "m-big" }] });
      }
      let buf = "";
      req.on("data", (c) => (buf += c));
      req.on("end", () => {
        const payload = JSON.parse(buf);
        SEEN.push(payload);
        if (req.headers.authorization !== "Bearer sk-good") return send(401, { error: { message: "Invalid API key" } });
        if (payload.response_format) return send(400, { error: { message: "response_format is not supported" } });
        send(200, { choices: [{ message: { content: "```json\n" + JSON.stringify(GOOD) + "\n```" } }], usage: { prompt_tokens: 120, completion_tokens: 30 } });
      });
    });
    srv.listen(0, "127.0.0.1", () => ok({ srv, base: `http://127.0.0.1:${srv.address().port}/v1` }));
  });
}

test("云端大脑：连通检查、密钥错误提示、JSON 模式不被支持时自动退回", async (t) => {
  const { srv, base } = await fakeProvider();
  t.after(() => srv.close());
  const b = new CloudBrain(base, "sk-good", "m-big");
  let [ok, msg] = await b.ping();
  assert.ok(ok && msg.includes("m-big"), msg);
  [ok, msg] = await new CloudBrain(base, "sk-good", "m-none").ping();
  assert.ok(!ok && msg.includes("m-small"), msg);
  [ok, msg] = await new CloudBrain(base, "sk-bad", "m-big").ping();
  assert.ok(!ok && msg.includes("401") && msg.includes("密钥"), msg);
  [ok, msg] = await new CloudBrain(base, "", "m-big").ping();
  assert.ok(!ok && msg.includes("密钥"), msg);
  assert.deepEqual(await b.models(), ["m-big", "m-small"]);
  assert.equal(b.jsonMode, true);
  const [entry, stats] = await b.think({ known_nodes: ["sec-intro"], known_terms: [], new_sentences: [{ n: 1, text: "你好" }] });
  assert.deepEqual([entry, stats.attempts], [GOOD, 1]);
  assert.equal(b.jsonMode, false, "服务商不认 response_format 后应该记住，下次不再带");
  assert.equal(SEEN.at(-1).messages[0].content, SYSTEM_PROMPT);
  assert.ok(!("response_format" in SEEN.at(-1)));
  assert.ok(!SEEN.at(-1).messages[1].content.includes("known_nodes"));
});

test("浏览器里的模型：用精简提示和材料，关掉思考", async () => {
  const seen = [];
  const engine = { chat: { completions: { create: async (p) => {
    seen.push(p);
    return { choices: [{ message: { content: JSON.stringify({ at: "sec-a", point: "x", add: [], terms: [], relations: [] }) } }], usage: { prompt_tokens: 99, completion_tokens: 12 } };
  } } } };
  const b = makeBrain("web", { model: "Qwen3.5-2B" }, engine);
  assert.equal(b.name, "web");
  const [entry, stats] = await b.think({ known_nodes: ["sec-a"], known_terms: [], titles: { "sec-a": [null, "A"] },
    outline: [{ id: "sec-a", title: "A", parent: null, explain: "很长的解释" }],
    glossary: [{ id: "knn", zh: "K 近邻", en: "KNN" }, { id: "svm", zh: "支持向量机", en: "SVM" }],
    new_sentences: [{ n: 1, text: "老师讲了 knn" }] });
  assert.equal(entry.at, "sec-a");
  assert.deepEqual([stats.read_tokens, stats.write_tokens], [99, 12]);
  const sent = JSON.parse(seen[0].messages[1].content);
  assert.equal(seen[0].messages[0].content, "/no_think\n" + COMPACT_SYSTEM_PROMPT);
  assert.deepEqual(sent.outline, [{ id: "sec-a", title: "A", parent: null }], "大纲不带解释");
  assert.deepEqual(sent.glossary, [{ id: "knn", zh: "K 近邻", en: "KNN" }], "术语表只留这段话里出现的");
  assert.equal(seen[0].max_tokens, 320);
});

test("材料精简：误听提示里“可能是”的术语也保留", () => {
  const r = compactContext({ outline: [{ id: "a", title: "A", parent: null, explain: "xx" }],
    glossary: [{ id: "knn", zh: "K 近邻", en: "KNN" }, { id: "svm", zh: "支持向量机", en: "SVM" }],
    new_sentences: [{ n: 1, text: "老师讲了knn" }], possible_mishearings: [{ wrong: "K and M", "可能是": "KNN" }] });
  assert.deepEqual(r.outline, [{ id: "a", title: "A", parent: null }]);
  assert.deepEqual(r.glossary, [{ id: "knn", zh: "K 近邻", en: "KNN" }]);
});

test("各档大脑的制造与默认值", async () => {
  assert.deepEqual(BRAINS.slice().sort(), ["agent", "cloud", "none", "ollama", "web"]);
  assert.equal(makeBrain("none").name, "none");
  assert.equal(makeBrain("ollama", { url: "http://localhost:11434/" }).url, "http://localhost:11434");
  assert.equal(makeBrain("agent").name, "missing");
  assert.equal(makeBrain("cloud", { url: "https://x/v1/", key: "k", model: "m" }).url, "https://x/v1");
  assert.equal(makeBrain("web", {}, null).compact, true);
  const [ok, msg] = await new Brain().ping();
  assert.deepEqual([ok, new OllamaBrain().name], [false, "ollama"]);
  const [ok2, msg2] = await new WebBrain(null).ping();
  assert.ok(!ok2 && msg2.includes("还没装好") && typeof msg === "string");
});
