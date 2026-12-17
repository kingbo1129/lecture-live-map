// 大脑：提示词、回答的解析与修补、校验，以及三档大脑（浏览器里的模型 / 云端接口 / 本地 Ollama）。
// 和 app/brain.py 是同一套规则，两边要一起改；tests-js/brain.test.mjs 用同样的用例核对两边结果一致。
// 不依赖任何第三方库，浏览器和 Node 里都能跑。

export const RELATION_KINDS = ["cause", "contrast", "step"];
export const MAX_POINT_LEN = 240;
export const ASIDE_ID = "aside";
export const UNCLEAR_ID = "unclear";   // 大脑用它表示“这段话听不出讲的是什么”，程序据此不改动当前位置
export const MAX_TERMS = 6;

export const SYSTEM_PROMPT = `你是一堂课上的实时笔记助手，帮助听课的人快速跟上老师的思路。
你会收到一份材料：课程大纲（outline：课件自带的节点，带 id、标题和解释）、术语表、课上最近新增的节点（nodes_added_in_class，避免重复新增）、候选节点（candidates：程序按这段话里出现的词从课件里找出的最相关节点，附命中的词）、老师正在讲的那页课件要点（可能没有）、以及老师刚刚说过的几句话（new_sentences，语音转写，可能有错字）。

你的任务不是重画大纲，而是说明“这一小段话让结构发生了什么变化”。
只输出一个 JSON 对象，不要输出任何解释，格式如下：
{
  "s": [第一句的编号, 最后一句的编号],
  "chapter": "这段话属于大纲里的哪一章或哪一小节（照抄标题）",
  "at": "要高亮的节点 id",
  "point": "老师现在的论点，不超过 50 字",
  "add": [{"id": "新节点id", "parent": "父节点id", "title": "不超过 20 字的小标题"}],
  "terms": ["这一段里第一次出现的术语 id"],
  "relations": [{"kind": "cause", "text": "A → B"}]
}

规则：
1. 大纲以课件为骨架。先看 candidates：把这段话和候选节点的标题、解释对一对，找出讲的就是这一段内容的那个节点；把它的标题写进 chapter，id 填进 at。candidates 里明显都不对时，才到大纲里另找。
2. 每一段都要找出老师讲的最具体的一个要点：一个例子、一句结论或一个步骤，新增一个节点记下它，挂在他正在讲的那一小节下面。标题直接写这个要点本身，不超过 20 字，例如“结论：准确率从 90% 到 100% 最难”“例子：手写体识别”“步骤：只给特征，模型输出标签”。只有这段话是纯过渡、重复讲过的内容或闲聊时，add 才是空列表 []。
3. at 必须是已有节点的 id，或者是本次 add 里的节点 id。parent 必须是已有节点的 id，或者是本次 add 里排在它前面的节点 id。只能用大纲里真实存在的 id。
4. 老师闲聊、和主线关系不大的内容（课程安排、跑题的话），才新增到“课堂插话”下面：parent 用 "aside"，at 用这个新节点的 id。没有这类内容就不要用 aside。
5. 优先高亮课件原有的节点。课上新增的节点，只有这一段确实在继续讲它的内容时才高亮它。每一段都要按这段话本身的内容重新判断。老师换了话题（比如从“怎么训练”讲到“用训练好的模型做预测”），at 就要跟着换到对应的节点；不要因为上一段在某个节点，这一段就留在那里。上一段高亮的节点只是参考。拿不准归到哪一节时，选上一级章节。
6. relations 只在老师明确讲出因果（cause）、对比（contrast）或步骤（step）时才给，最多 1 条，写成“A → B”。
7. terms 只填术语表里确实在这一段出现的术语 id。
8. 新节点 id 用 2 到 3 个英文单词加短横线，总共不超过 16 个字符，不能和已有节点重复。
9. 只输出 JSON。
10. 这段话听不清、不成句，或者看不出它和课件哪一部分有关时，不要猜：at 填 "unclear"，point 填 ""，add、terms、relations 都是 []。宁可不动，也不要编。

下面是一个格式示例（内容只是示意，节点 id 要换成大纲里真实的）：
老师这段话：“神经网络可以想象成很多层筛子，一层一层把特征筛出来，最后再判断。”
{"s": [12, 12], "chapter": "人工神经网络", "at": "sec-nn", "point": "用“多层筛子”类比神经网络：逐层提取特征，最后做判断。", "add": [{"id": "nn-sieve", "parent": "sec-nn", "title": "类比：神经网络像多层筛子"}], "terms": [], "relations": []}
老师这段话：“不管怎么学，模型也很难做到百分之百准确。”（大纲里有“能力与局限”一节）
{"s": [14, 14], "chapter": "能力与局限", "at": "sec-limits", "point": "模型很难做到完全准确。", "add": [{"id": "not-perfect", "parent": "sec-limits", "title": "结论：模型很难做到百分之百准确"}], "terms": [], "relations": []}
老师这段话：“好，那我们接下来看下一页。”
{"s": [15, 15], "chapter": "能力与局限", "at": "sec-limits", "point": "翻到下一页，继续往下讲。", "add": [], "terms": [], "relations": []}
老师这段话：“期中之后我们再讲这个，现在先看下一页。”
{"s": [13, 13], "chapter": "课堂插话", "at": "schedule-midterm", "point": "课程安排：这部分内容放到期中之后讲。", "add": [{"id": "schedule-midterm", "parent": "aside", "title": "安排：这个内容放到期中之后讲"}], "terms": [], "relations": []}`;

// 给上下文只有 4096 tokens 的小模型用的精简版：规则保留，示例只留一个；
// s 和 chapter 不用模型写（s 由程序按批次确定，chapter 由程序从 at 的标题算出来）。
export const COMPACT_SYSTEM_PROMPT = `你是课堂上的实时笔记助手，帮助听课的人跟上老师的思路。
材料里：outline 是课件大纲（每个节点有 id、title、parent）；glossary 是术语表（id、zh、en）；candidates 是程序按老师这段话找出的最相关节点；nodes_added_in_class 是课上已经新增的节点（不要重复新增）；previous_node 是上一段高亮的节点，只是参考；new_sentences 是老师刚说的话（语音转写，可能有错字）。
只输出一个 JSON 对象，不要解释，格式如下：
{"at": "要高亮的节点 id", "point": "老师现在的论点，不超过 40 字", "add": [{"id": "新节点id", "parent": "父节点id", "title": "不超过 20 字的小标题"}], "terms": ["这一段里出现的术语 id"], "relations": [{"kind": "cause", "text": "A → B"}]}

规则：
1. 先在 candidates 里找出讲的就是这段内容的节点，把它的 id 填进 at；都不对再到 outline 里找，拿不准就选上一级章节。每一段都按这段话本身重新判断，老师换了话题，at 就要跟着换。
2. 每段都找出老师讲的最具体的一个要点（一个例子、一句结论或一个步骤），新增一个节点，挂在他正在讲的那一小节下面，标题直接写这个要点。只有纯过渡、重复讲过的内容或闲聊时，add 才是 []。
3. at 和 parent 只能用 outline、nodes_added_in_class 里真实存在的 id，或者本次 add 里的节点 id。
4. 课程安排、和主线关系不大的话，才放 "aside" 下面。relations 最多 1 条，老师明确讲了因果（cause）、对比（contrast）或步骤（step）才给，否则 []。terms 只填 glossary 里这段话确实出现的。
5. 新节点 id 用 2 到 3 个英文单词加短横线，不超过 16 个字符。
6. 这段话听不清、不成句，或者看不出它和课件哪一部分有关时，不要猜：at 填 "unclear"，point 填 ""，add、terms、relations 都是 []。

示例：老师这段话：“神经网络可以想象成很多层筛子，一层一层把特征筛出来，最后再判断。”（大纲里有节点 sec-nn“人工神经网络”）
{"at": "sec-nn", "point": "用“多层筛子”类比神经网络：逐层提取特征，最后做判断。", "add": [{"id": "nn-sieve", "parent": "sec-nn", "title": "类比：神经网络像多层筛子"}], "terms": [], "relations": []}`;

// 常见的 OpenAI 兼容服务商。地址按各家文档填写；模型名各家经常改，所以由使用者自己填。
export const CLOUD_PRESETS = {
  deepseek: { label: "DeepSeek", url: "https://api.deepseek.com/v1", example: "deepseek-chat" },
  qwen: { label: "通义千问（阿里云百炼）", url: "https://dashscope.aliyuncs.com/compatible-mode/v1", example: "qwen-plus" },
  glm: { label: "智谱 GLM", url: "https://open.bigmodel.cn/api/paas/v4", example: "glm-4.7-flash" },
  siliconflow: { label: "硅基流动 SiliconFlow", url: "https://api.siliconflow.cn/v1", example: "XingChenAGI/Xing4.0-29B" },
  kimi: { label: "Kimi（月之暗面）", url: "https://api.moonshot.cn/v1", example: "moonshot-v1-8k" },
  doubao: { label: "豆包（火山方舟）", url: "https://ark.cn-beijing.volces.com/api/v3", example: "填控制台里的接入点 ID 或模型 ID" },
  openai: { label: "OpenAI", url: "https://api.openai.com/v1", example: "gpt-4o-mini" },
  custom: { label: "自定义（OpenAI 兼容）", url: "", example: "模型名" },
};

// 浏览器里自带的模型（WebLLM 预编译）。只收 2B 这一档：实测在浏览器里 4B 每段要 25 秒以上，不可用。
// lib 是模型对应的运行库文件（web/vendor/web-llm-libs/），download 是首次使用要下载的量。
export const WEB_MODELS = {
  "Qwen3.5-2B-q4f16_1-MLC": { label: "Qwen3.5 2B", download: "约 1 GB", context: 4096, lib: "Qwen3.5-2B-q4f16_1_cs1k-webgpu.wasm" },
};
export const DEFAULT_WEB_MODEL = "Qwen3.5-2B-q4f16_1-MLC";

export class JsonError extends Error {}
export class HttpError extends Error {
  constructor(code, body) {
    super(`HTTP ${code}`);
    this.code = code;
    this.body = body;
  }
}

const list = (v) => (Array.isArray(v) ? v : []);
const isObject = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
// 错误提示里怎么打印一个不是字符串的值：和 Python 版的写法对齐（{"id":5}、null），方便两边逐字比对
const show = (v) => (typeof v === "string" ? v : JSON.stringify(v));

// 把材料的精简版：大纲去掉解释，术语表只留这段话里出现的（含误听提示里“可能是”的）。
// 没出现的术语模型本来就不该输出，所以这样砍不丢信息。其余保持不变。
export function compactContext(ctx) {
  const out = { ...ctx };
  out.outline = (ctx.outline || []).map((n) => ({ id: n.id, title: n.title, parent: n.parent ?? null }));
  const text = (ctx.new_sentences || []).map((s) => s.text).join("").toLowerCase();
  const hints = (ctx.possible_mishearings || []).map((h) => String(h["可能是"] ?? "")).join(" ").toLowerCase();
  out.glossary = (ctx.glossary || []).filter((t) => (t.zh && text.includes(t.zh)) || (t.en && (text + " " + hints).includes(t.en.toLowerCase())));
  return out;
}

function checkCommon(entry, knownNodes, knownTerms, local, tag) {
  const errors = [];
  const adds = entry.add ?? [];
  if (!Array.isArray(adds)) return [`${tag}: add 应为列表`];
  for (const n of adds) {
    if (!isObject(n)) { errors.push(`${tag}: add 里有一项不是对象`); continue; }
    const nid = n.id;
    if (typeof nid !== "string" || !nid.trim()) { errors.push(`${tag}: 新增节点缺少 id`); continue; }
    if (knownNodes.has(nid) || local.has(nid)) errors.push(`${tag}: 节点 id 重复：${nid}`);
    local.add(nid);
        if (!knownNodes.has(n.parent) && !local.has(n.parent)) errors.push(`${tag}: 节点 ${nid} 的父节点不存在：${show(n.parent)}`);
    if (!String(n.title ?? "").trim()) errors.push(`${tag}: 节点 ${nid} 没有标题`);
  }
  if (entry.at !== UNCLEAR_ID && !knownNodes.has(entry.at) && !local.has(entry.at)) errors.push(`${tag}: 高亮的节点不存在：${show(entry.at)}`);
  const terms = entry.terms ?? [];
  if (!Array.isArray(terms)) errors.push(`${tag}: terms 应为列表`);
  else for (const tid of terms) if (!knownTerms.has(tid)) errors.push(`${tag}: 术语不存在：${show(tid)}`);
  const rels = entry.relations ?? [];
  if (!Array.isArray(rels)) errors.push(`${tag}: relations 应为列表`);
  else for (const r of rels) {
    if (!isObject(r) || !RELATION_KINDS.includes(r.kind) || !r.text) errors.push(`${tag}: 关系链格式不对：${JSON.stringify(r)}`);
  }
  const point = entry.point;
  if (entry.at !== UNCLEAR_ID && (typeof point !== "string" || !point.trim())) errors.push(`${tag}: 缺少当前讲解点`);
  else if ([...point].length > MAX_POINT_LEN) errors.push(`${tag}: 当前讲解点超过 ${MAX_POINT_LEN} 字`);
  return errors;
}

// 检查实时模式下的一条指令。空数组表示合格。句子范围 s 由程序按批次确定，不检查。
export function validateInstruction(entry, knownNodes, knownTerms) {
  if (!isObject(entry)) return ["指令不是 JSON 对象"];
  return checkCommon(entry, knownNodes, knownTerms, new Set(), "指令");
}

// 把小模型常犯的、不影响意思的错误就地修好，而不是整段丢掉。
//   术语、关系链里不认识的条目：去掉。
//   新增节点的父节点不存在、没有标题：去掉这个节点，后面引用它的地方改成它的父节点。
//   同一父节点下已有同名节点：当作重复、去掉，引用它的地方改成那个已有节点。
//   新增节点 id 和已有的重复（但不是同名节点）：换个不重复的 id。
// 高亮节点和当前讲解点修不了，留给校验报错、让模型重做。
// titles：{节点 id: [父节点 id, 标题]}，用来判断新增节点是不是已有的节点。
export function repairInstruction(entry, knownNodes, knownTerms, titles = {}) {
  const out = { ...entry };
  out.terms = list(entry.terms).filter((t) => typeof t === "string" && knownTerms.has(t)).slice(0, MAX_TERMS);
  out.relations = list(entry.relations)
    .filter((r) => isObject(r) && RELATION_KINDS.includes(r.kind) && String(r.text ?? "").trim())
    .map((r) => ({ kind: r.kind, text: String(r.text).trim() }))
    .slice(0, 1);
  const kept = [];
  const finalIds = new Set();
  const alias = new Map(); // 原 id → 现在指的节点 id（被去掉的节点指向它的父节点）
  for (const n of list(entry.add)) {
    if (!isObject(n)) continue;
    const title = String(n.title ?? "").trim();
    const parent = alias.get(n.parent) ?? n.parent;
    let orig = typeof n.id === "string" ? n.id : "";
    if (!title || (!knownNodes.has(parent) && !finalIds.has(parent))) {
      if (orig && knownNodes.has(parent)) alias.set(orig, parent);
      continue;
    }
    if (!orig.trim()) orig = "pt-" + (knownNodes.size + kept.length + 1);
    const taken = new Set([...knownNodes, ...finalIds, ...alias.values()]);
    const sameKnown = Object.keys(titles).filter((k) => knownNodes.has(k) && titles[k][0] === parent && titles[k][1].trim() === title);
    const sameNew = kept.filter((k) => k.parent === parent && k.title === title).map((k) => k.id);
    if (sameKnown.length || sameNew.length) {
      // 同一父节点下已经有同名节点：这是重复，不再新增；引用它的地方指向那个已有节点
      alias.set(orig, (sameKnown.length ? sameKnown : sameNew)[0]);
      continue;
    }
    if (taken.has(orig)) {
      let i = 2;
      while (taken.has(`${orig}-${i}`)) i++;
      orig = `${orig}-${i}`;
    }
    alias.set(typeof n.id === "string" ? n.id : "", orig);
    finalIds.add(orig);
    kept.push({ id: orig, parent, title, explain: n.explain ? String(n.explain) : "" });
  }
  out.add = kept;
  if (typeof out.at === "string") out.at = alias.get(out.at) ?? out.at;
  if (typeof out.point === "string") out.point = out.point.trim().slice(0, MAX_POINT_LEN);
  return out;
}

// 把一条合格指令整理成发给页面的样子。
export function normalize(entry) {
  return {
    at: entry.at ?? null,
    point: entry.point ?? "",
    add: list(entry.add).filter(isObject).map((n) => ({ id: n.id, parent: n.parent, title: n.title, explain: n.explain ?? "" })),
    terms: [...list(entry.terms)],
    relations: list(entry.relations).filter(isObject).map((r) => ({ kind: r.kind, text: r.text })),
  };
}

// 把模型的回答解析成一个 JSON 对象。容忍 ``` 代码块和前后多出来的话。
export function parseJsonObject(raw) {
  const text = (raw || "").trim();
  const candidates = [text];
  if (text.includes("```")) {
    const parts = text.split("```");
    if (parts.length > 1) {
      const i = parts[1].indexOf("\n");
      candidates.push(i >= 0 ? parts[1].slice(i + 1) : parts[1]);
    }
  }
  const first = text.indexOf("{"), last = text.lastIndexOf("}");
  if (first >= 0 && last > first) candidates.push(text.slice(first, last + 1));
  for (const c of candidates) {
    try {
      const entry = JSON.parse(c);
      if (isObject(entry)) return entry;
    } catch { /* 试下一个 */ }
  }
  throw new JsonError("回答里没有 JSON 对象");
}

export function shortError(exc) {
  if (exc instanceof HttpError) return `服务商返回 ${exc.code}：${exc.body}`;
  return String((exc && exc.message) || exc).slice(0, 200);
}

export function authHint(code) {
  return { 401: "密钥不对或没有权限", 403: "密钥没有权限，或这个账号不能从所在地区访问", 404: "地址不对，或没有这个模型" }[code] || "";
}

export class Brain {
  constructor() {
    this.name = "none";
    this.systemPrompt = SYSTEM_PROMPT;
    this.compact = false; // 为 true 时材料先过 compactContext（给上下文只有 4096 的小模型）
    this.maxTokens = 600;
  }

  /** 返回 [是否连上, 提示文字] */
  async ping() {
    return [false, "还没有选择大脑"];
  }

  /** 返回 [指令, 统计信息]。指令为 null 表示这次放弃。 */
  async think(context) {
    return [null, { ms: 0, error: "这个大脑不会思考" }];
  }
}

// “调用一次，不合格就把错误告诉它重试一次”的流程。各种对话式接口共用。
export class ChatBrain extends Brain {
  constructor() {
    super();
    this.name = "chat";
  }

  /** 返回 [模型的回答, 计时]。网络和服务的错误直接抛出；回答不是 JSON 由 think 处理。 */
  async _chat(messages, numPredict) {
    throw new Error("这个大脑没有实现 _chat");
  }

  async think(context) {
    // known_nodes / known_terms / titles 只用于本地校验和修补，不发给模型（大纲和术语表里已经有）
    const visible = {};
    for (const [k, v] of Object.entries(context)) if (!["known_nodes", "known_terms", "titles"].includes(k)) visible[k] = v;
    const user = JSON.stringify(this.compact ? compactContext(visible) : visible);
    const knownNodes = new Set(context.known_nodes || []);
    const knownTerms = new Set(context.known_terms || []);
    const titles = context.titles || {};
    const stats = { ms: 0, attempts: 0, error: "" };
    const messages = [{ role: "system", content: this.systemPrompt }, { role: "user", content: user }];
    for (const attempt of [1, 2]) {
      const t0 = Date.now();
      stats.attempts = attempt;
      let raw = "", entry, timing = {};
      try {
        [raw, timing] = await this._chat(messages, this.maxTokens);
        for (const key of ["read_tokens", "read_ms", "write_tokens", "write_ms", "load_ms"]) stats[key] = (stats[key] || 0) + (timing[key] || 0);
        entry = parseJsonObject(raw);
      } catch (exc) {
        if (exc instanceof JsonError) {
          // 回答里没有 JSON（多半是输出太长被截断，或者夹了太多解释）：让它重做一次
          stats.error = `返回的不是合法 JSON：${exc.message}`;
          stats.ms += Date.now() - t0;
          if (attempt === 2) break;
          if (raw.trim()) messages.push({ role: "assistant", content: raw });
          messages.push({ role: "user", content: "上面的输出里没有合法的 JSON 对象。请只输出一个完整的 JSON 对象，不要输出任何别的文字，不要解释。" });
          continue;
        }
        stats.error = `调用失败：${shortError(exc)}`;
        stats.ms += Date.now() - t0;
        break;
      }
      stats.ms += Date.now() - t0;
      entry = repairInstruction(entry, knownNodes, knownTerms, titles);
      const errors = validateInstruction(entry, knownNodes, knownTerms);
      if (!errors.length) return [entry, stats];
      stats.error = errors.slice(0, 4).join("；");
      messages.push({ role: "assistant", content: JSON.stringify(entry) });
      messages.push({ role: "user", content: "上面的输出不合格：" + stats.error + "。请修正后重新输出完整的 JSON。" });
    }
    return [null, stats];
  }
}

async function fetchJson(url, options, timeoutMs) {
  let res;
  try {
    res = await fetch(url, { ...options, signal: AbortSignal.timeout(timeoutMs) });
  } catch (exc) {
    // 浏览器里被跨域拦掉时看不到具体原因，提示得直白一点
    throw new Error(/Failed to fetch|NetworkError|Load failed/i.test(String(exc && exc.message)) ? "连不上（网络不通，或者对方不允许网页直接访问）" : String(exc.message || exc));
  }
  const body = await res.text();
  if (!res.ok) throw new HttpError(res.status, body.slice(0, 200));
  try {
    return JSON.parse(body);
  } catch {
    throw new JsonError("服务商返回的不是 JSON");
  }
}

// 本地 Ollama。网页直接访问它需要它允许这个来源：启动前设 OLLAMA_ORIGINS=*（本机 localhost 页面不用设）。
export class OllamaBrain extends ChatBrain {
  constructor(url = "http://localhost:11434", model = "") {
    super();
    this.name = "ollama";
    this.url = url.replace(/\/+$/, "");
    this.model = model;
  }

  /** 模型列表；连不上时返回 null（空列表和连不上是两回事，要说清楚）。 */
  async models() {
    try {
      return ((await fetchJson(`${this.url}/api/tags`, {}, 5000)).models || []).map((m) => m.name || "");
    } catch { return null; }
  }

  // Ollama 默认只允许本机的网页（localhost / 127.0.0.1）访问；从在线地址用要放开来源。
  static originHint() {
    const origin = typeof location !== "undefined" ? location.origin : "";
    return `网页从 ${origin || "这个地址"} 访问 Ollama，默认只允许 localhost 来源。请启动 Ollama 时设置环境变量 OLLAMA_ORIGINS=${origin || "*"}` +
      "（例如：OLLAMA_ORIGINS=* ollama serve），然后刷新模型列表。用本地助手打开的页面不受影响。"
      + "已经设置过还是连不上：新版 Chrome 会拦住网页对本机的访问，地址栏旁边会弹“允许访问本地网络”的提示，请点允许；"
      + "地址要填 Ollama 本身的端口（通常是 http://localhost:11434），前面有别的代理时填代理后面的那个端口。";
  }

  async ping() {
    const names = await this.models();
    if (names === null) return [false, `连不上 Ollama（${this.url}）。${OllamaBrain.originHint()}`];
    if (!names.length) return [false, "Ollama 里没有任何模型，请先拉取一个模型"];
    if (this.model && !names.some((n) => n === this.model || n.split(":")[0] === this.model)) {
      return [false, `Ollama 里没有模型 ${this.model}，现有：${names.join(", ")}`];
    }
    return [true, `已连接，模型 ${this.model || names[0]}`];
  }

  async _chat(messages, numPredict) {
    const data = await fetchJson(`${this.url}/api/chat`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      // keep_alive：上课期间别把模型卸掉，否则每次都要重新加载
      body: JSON.stringify({ model: this.model, messages, stream: false, format: "json", think: false, keep_alive: "30m",
        options: { temperature: 0.2, num_predict: numPredict } }),
    }, 180000);
    const ns = 1e6;
    const timing = { read_tokens: data.prompt_eval_count || 0, read_ms: Math.round((data.prompt_eval_duration || 0) / ns),
      write_tokens: data.eval_count || 0, write_ms: Math.round((data.eval_duration || 0) / ns), load_ms: Math.round((data.load_duration || 0) / ns) };
    return [(data.message || {}).content || "", timing];
  }
}

// 云端大模型，OpenAI 兼容的对话接口。使用者自己填地址、密钥和模型名，费用走使用者自己的账号。
// 注意：有的服务商不允许网页直接访问（跨域），那种情况下只能在本地助手模式下由助手转发。
export class CloudBrain extends ChatBrain {
  constructor(url = "", key = "", model = "") {
    super();
    this.name = "cloud";
    this.url = url.replace(/\/+$/, "");
    this.key = key;
    this.model = model;
    this.jsonMode = true; // 先用 JSON 模式；服务商不认这个参数时自动去掉
  }

  _headers() {
    return { "Content-Type": "application/json", Authorization: `Bearer ${this.key}` };
  }

  async models() {
    try {
      const data = await fetchJson(`${this.url}/models`, { headers: this._headers() }, 10000);
      return (data.data || []).filter((m) => isObject(m) && m.id).map((m) => m.id).sort().slice(0, 200);
    } catch (exc) {
      if (exc instanceof HttpError && exc.code === 404) return []; // 这家服务商不提供模型列表，不算错
      return [];
    }
  }

  async ping() {
    if (!this.url || !this.model) return [false, "请填接口地址和模型名"];
    if (!this.key) return [false, "请填 API 密钥"];
    // 先读模型列表：不花钱，也能顺便核对密钥和模型名。服务商不提供列表时，再发一条最短的对话。
    let ids;
    try {
      ids = await this.models();
    } catch (exc) {
      if (exc instanceof HttpError) return [false, `服务商返回 ${exc.code}：${authHint(exc.code)}；${exc.body}`.replace(/[：；]+$/, "")];
      return [false, `连不上 ${this.url}：${shortError(exc)}`];
    }
    if (ids.length) {
      if (!ids.includes(this.model)) return [false, `服务商的模型列表里没有 ${this.model}，例如：${ids.slice(0, 5).join("、")}`];
      return [true, `已连接，模型 ${this.model}`];
    }
    const t0 = Date.now();
    try {
      await this._request({ model: this.model, max_tokens: 5, stream: false, messages: [{ role: "user", content: "只回复 ok" }] }, 20000);
      return [true, `已连接，模型 ${this.model}，响应 ${((Date.now() - t0) / 1000).toFixed(1)} 秒`];
    } catch (exc) {
      if (exc instanceof HttpError) return [false, `服务商返回 ${exc.code}：${authHint(exc.code)}；${exc.body}`.replace(/[：；]+$/, "")];
      return [false, `连不上 ${this.url}：${shortError(exc)}`];
    }
  }

  async _request(payload, timeoutMs) {
    const data = await fetchJson(`${this.url}/chat/completions`, { method: "POST", headers: this._headers(), body: JSON.stringify(payload) }, timeoutMs);
    const choice = (data.choices || [])[0] || {};
    return [(choice.message || {}).content || "", data.usage || {}];
  }

  async _chat(messages, numPredict) {
    const payload = { model: this.model, messages, stream: false, temperature: 0.2, max_tokens: numPredict };
    if (this.jsonMode) payload.response_format = { type: "json_object" };
    const t0 = Date.now();
    let content, usage;
    try {
      [content, usage] = await this._request(payload, 120000);
    } catch (exc) {
      if (exc instanceof HttpError && [400, 422].includes(exc.code) && this.jsonMode) {
        this.jsonMode = false;
        delete payload.response_format;
        [content, usage] = await this._request(payload, 120000);
      } else throw exc;
    }
    return [content, { read_tokens: usage.prompt_tokens || 0, write_tokens: usage.completion_tokens || 0, read_ms: 0, write_ms: 0, load_ms: 0, total_ms: Date.now() - t0 }];
  }
}

// 浏览器里的轻量模型（WebLLM 装好的 engine）。上下文只有 4096 tokens，所以用精简提示和材料。
export class WebBrain extends ChatBrain {
  constructor(engine, model = "") {
    super();
    this.name = "web";
    this.engine = engine;
    this.model = model;
    this.compact = true;
    this.maxTokens = 320;
    // Qwen3 系列默认会先输出一段思考，/no_think 关掉它；别的模型不认这行也不碍事
    this.systemPrompt = "/no_think\n" + COMPACT_SYSTEM_PROMPT;
  }

  async ping() {
    if (!this.engine) return [false, "浏览器里的模型还没装好"];
    return [true, `浏览器里的模型 ${this.model || ""} 已装好（比较粗、比较慢；想要更准可以填云端密钥或用本地 Ollama）`];
  }

  async _chat(messages, numPredict) {
    const t0 = Date.now();
    const res = await this.engine.chat.completions.create({ messages, temperature: 0.2, max_tokens: numPredict });
    const u = res.usage || {};
    return [((res.choices || [])[0] || {}).message?.content || "", { read_tokens: u.prompt_tokens || 0, write_tokens: u.completion_tokens || 0,
      read_ms: 0, write_ms: 0, load_ms: 0, total_ms: Date.now() - t0 }];
  }
}

export class MissingBrain extends Brain {
  constructor(label) {
    super();
    this.label = label;
    this.name = "missing";
  }
  async ping() { return [false, `${this.label} 还没有接入。现在可以选浏览器里的模型、本地模型（Ollama）或云端大模型。`]; }
  async think() { return [null, { ms: 0, error: `${this.label} 还没有接入` }]; }
}

export const BRAINS = ["none", "ollama", "agent", "cloud", "web"];

// engine：none / web / ollama / cloud / agent。web 需要先把 engine 传进来（见 webllm.js 的 loadWebBrain）。
export function makeBrain(engine, cfg = {}, webEngine = null) {
  if (engine === "ollama") return new OllamaBrain(cfg.url || "http://localhost:11434", cfg.model || "");
  if (engine === "cloud") return new CloudBrain(cfg.url, cfg.key, cfg.model);
  if (engine === "web") return new WebBrain(webEngine, cfg.model || "");
  if (engine === "agent") return new MissingBrain("你的 agent");
  return new Brain();
}
