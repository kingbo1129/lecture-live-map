// 浏览器自带语音识别的测试：用一个假的 SpeechRecognition 类，检查自动重新开始、最终结果的时间、出错时的处理、接到整理器上的效果。
// 真麦克风只能真人试（tools/mic_lab_test.py 起一个 Chrome 窗口，由人念一段）。
import assert from "node:assert/strict";
import { test } from "node:test";
import { Brain } from "../web/core/brain.js";
import { BrowserSpeech, connectSpeech } from "../web/core/asr-browser.js";
import { LiveOrganizer, MIN_CHARS_FOR_BRAIN } from "../web/core/live-core.js";
import { makeCourse } from "../web/core/course.js";

// 假的识别器：页面里所有实例都登记在 SR.all 里，由测试触发事件
function makeSR() {
  const SR = function () {};
  SR.all = [];
  SR.construct = () => {
    const rec = { lang: "", continuous: false, interimResults: false, started: 0, stopped: 0 };
    rec.start = function () { this.started++; SR.all.push(this); };
    rec.stop = function () { this.stopped++; };
    return rec;
  };
  return SR;
}

const result = (rec, transcript, isFinal) => rec.onresult({ resultIndex: 0, results: [{ 0: { transcript }, isFinal }] });

function harness() {
  let clock = 1000000;
  const SR = makeSR();
  SR.prototype = SR.construct().constructor.prototype; // new this.SR() 要能构造
  const RealCtor = function () { return SR.construct(); };
  const finals = [], partials = [], states = [];
  const speech = new BrowserSpeech({ SR: RealCtor, now: () => clock, onFinal: (r) => finals.push(r), onPartial: (t) => partials.push(t), onState: (s, m) => states.push([s, m]) });
  return { speech, finals, partials, states, SR, tick: (ms) => { clock += ms; } };
}

test("没有自带识别的浏览器：start 返回 false 并说明原因", async () => {
  const states = [];
  const speech = new BrowserSpeech({ SR: null, onState: (s, m) => states.push([s, m]) });
  assert.equal(await speech.start(), false);
  assert.match(states[0][1], /没有自带语音识别/);
});

test("临时结果先出来，最终结果带估算的时间", async () => {
  const h = harness();
  h.tick(5000);                         // 页面开始上课 5 秒后才开始听
  await h.speech.start();
  const rec = h.SR.all[0];
  rec.onstart();
  h.tick(2000);
  result(rec, "在准确率上面", false);
  h.tick(1000);
  result(rec, "去不断的提升", true);
  assert.deepEqual(h.partials, ["在准确率上面"]);
  assert.equal(h.finals.length, 1);
  assert.equal(h.finals[0].text, "去不断的提升");
  assert.equal(h.finals[0].start, 5);   // 上课 5 秒后才开始听；时间按“这段从何时开始听”算
  assert.equal(h.finals[0].end, 8);
  assert.equal(h.finals[0].ms, 3000);
  // 同一段里第二个最终结果：从上一个结束处算起
  h.tick(1500);
  result(rec, "第二句", true);
  assert.deepEqual([h.finals[1].start, h.finals[1].end], [8, 9.5]);
});

test("识别自己停下来会自动重新开始；no-speech 不算出错", async () => {
  const h = harness();
  await h.speech.start();
  const first = h.SR.all[0];
  first.onstart();
  h.tick(2000);
  first.onerror({ error: "no-speech" });
  first.onend();                        // 安静几秒后 Chrome 会自己结束
  assert.equal(h.SR.all.length, 2, "应重新开一个识别器");
  assert.equal(h.speech.restarts, 2);
  const second = h.SR.all[1];
  second.onstart();
  h.tick(1000);
  result(second, "又开始说了", true);
  assert.equal(h.finals[0].start, 2);   // 第二个识别器是在 2 秒时开始听的
  assert.ok(!h.states.some(([s]) => s === "error"), "no-speech 不该当成错误");
});

test("网络错误、没有权限：停下来，说清楚原因，不再自动重启", async () => {
  for (const [code, pattern] of [["network", /代理/], ["not-allowed", /麦克风权限/], ["service-not-allowed", /系统/]]) {
    const h = harness();
    await h.speech.start();
    const rec = h.SR.all[0];
    rec.onstart();
    rec.onerror({ error: code });
    if (rec.onend) rec.onend();        // stop 之后 onend 已被摘掉；这里模拟极端情况
    assert.equal(h.speech.running, false, code);
    assert.equal(h.SR.all.length, 1, code + " 不该重启");
    const err = h.states.find(([s]) => s === "error");
    assert.ok(err && pattern.test(err[1]), code + "：" + JSON.stringify(h.states));
  }
});

test("stop 之后不再重启", async () => {
  const h = harness();
  await h.speech.start();
  const rec = h.SR.all[0];
  h.speech.stop();
  rec.onend && rec.onend();
  assert.equal(h.SR.all.length, 1);
  assert.equal(rec.stopped, 1);
});

test("接到整理器上：最终结果被切句、纠正术语、攒批；临时结果发 partial 事件", async () => {
  const pkg = { id: "t", title: "T", slide_count: 0, outline: [], pages: [],
    glossary: [{ id: "knn", zh: "KNN", en: "knn", mishearings: [{ wrong: "K N N", to: "KNN", risk: "safe" }] }] };
  const org = new LiveOrganizer(makeCourse(pkg), new Brain());
  let clock = org.startedAt + 2000;      // 上课 2 秒后才开始听
  const SR = makeSR();
  const RealCtor = function () { return SR.construct(); };
  const speech = connectSpeech(org, new BrowserSpeech({ SR: RealCtor, now: () => clock }));
  await speech.start();
  const rec = SR.all[0];
  rec.onstart();
  clock += 4000;
  result(rec, "K N N 是一种分类方法", false);
  const partial = org.events.at(-1);
  assert.deepEqual([partial.type, partial.text], ["partial", "K N N 是一种分类方法"]);
  clock += 2000;
  result(rec, "K N N 是一种分类方法。它很好用。", true);
  const s = org.events.find((e) => e.type === "sentence");
  assert.equal(s.raw, "K N N 是一种分类方法。它很好用。");
  assert.equal(s.t_start, 2);   // 从开始听的时刻算起
  assert.equal(s.t_end, 8);     // 到出最终结果的时刻
  assert.equal(org.pending[0].text, "KNN 是一种分类方法。它很好用。");
  assert.equal(org.audioSeconds, 6);
  assert.equal(org.readyBatch(), null, "不够一批");
  speech.stop();
});

const w = (n, seed) => [...seed.repeat(20)].slice(0, n).join("");
test("滚动提交：老师连着讲不停顿，也每隔约 20 字出一句；最终结果只交剩下的", async () => {
  const h = harness();
  await h.speech.start();
  const rec = h.SR.all[0];
  rec.onstart();
  const a = w(20, "监督学习分类"), b = w(20, "带标签的例子"), c = w(20, "从特征猜类别");
  result(rec, a.slice(0, 18), false);
  assert.equal(h.finals.length, 0, "不够稳定，先不交");
  result(rec, a, false);
  assert.equal(h.finals.length, 0, "只多 2 字，还不够");
  result(rec, a + b.slice(0, 10), false);
  assert.deepEqual(h.finals.map((f) => f.text), [a], "比已交的多出 10 字：前面的 20 字稳定了");
  result(rec, a + b + c.slice(0, 9), false);
  assert.deepEqual(h.finals.map((f) => f.text), [a, b]);
  result(rec, a + b + c, true);
  assert.deepEqual(h.finals.map((f) => f.text), [a, b, c], "最终结果只补上没交的尾巴");
  assert.equal(h.speech.committed, "");
  rec.onend();                               // 下一段重新开始
  const next = h.SR.all[1];
  next.onstart();
  result(next, "然后讲回归", true);
  assert.deepEqual(h.finals.at(-1).text, "然后讲回归");
});

test("滚动提交：临时结果改口时对不上已交的，不重复交；太短的尾巴不要", async () => {
  const h = harness();
  await h.speech.start();
  const rec = h.SR.all[0];
  rec.onstart();
  const a = w(20, "监督学习分类"), b = w(20, "带标签的例子");
  result(rec, a + b.slice(0, 8), false);
  assert.deepEqual(h.finals.map((f) => f.text), [a]);
  result(rec, "回归问题" + b, false);        // 前面改口了，和已交的对不上
  assert.equal(h.finals.length, 1, "不交");
  result(rec, "回归问题" + b + "呢", true);
  // 最终结果与已交的没有共同前缀：剩下的整体交出去（长度够）
  assert.deepEqual(h.finals.map((f) => f.text), [a, "回归问题" + b + "呢"]);
  result(rec, "好的", true);                // 新的一句从头开始，短的也要
  assert.deepEqual(h.finals.at(-1).text, "好的");
});
