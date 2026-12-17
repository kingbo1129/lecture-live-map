// 没有本地助手时的网页版：课程包、设置、大脑、识别、实时整理全部在浏览器里完成。
// 页面（app.js）启动时先探一下有没有本地助手，没有就动态加载这个模块，把“要问本地程序的几件事”都交给它：
//   课程包     课前在“课件”按钮里上传课件（PDF / PPTX / DOCX，浏览器里直接生成），或打开一份 course_package.json，或地址里带 ?pkg=网址
//   设置       三档大脑：云端密钥 / 浏览器自带模型 / 本地 Ollama（加“不用大脑”）；只存在这台浏览器里
//   上课       浏览器自带语音识别 → 实时整理 → 事件（和本地助手发出的事件同一个格式）
//   课中刷新   事件存在浏览器里，刷新后按原样重放

import { CLOUD_PRESETS, DEFAULT_WEB_MODEL, WEB_MODELS, makeBrain } from "./brain.js";
import { loadWebBrain, supportsWebGPU } from "./webllm.js";
import { BrowserSpeech, connectSpeech, speechSupported } from "./asr-browser.js";
import { LiveOrganizer } from "./live-core.js";

export { CLOUD_PRESETS, DEFAULT_WEB_MODEL, WEB_MODELS, speechSupported };
import { coursePublic, makeCourse } from "./course.js";

const SETTINGS_KEY = "lecture-web-settings";
const COURSES_KEY = "lecture-web-courses";
const sessionKey = (id) => `lecture-web-session:${id}`;

const read = (key, fallback) => {
  try {
    const v = JSON.parse(localStorage.getItem(key));
    return v ?? fallback;
  } catch (e) { return fallback; }
};
const write = (key, value) => { try { localStorage.setItem(key, JSON.stringify(value)); } catch (e) { /* 存不下就算了 */ } };

// 页面用的可变状态：当前设置、当前课程包（模块本身不能改，所以放在这个对象里）
export const state = { settings: null, pkg: null };

/* ---------- 设置 ---------- */
export const WEB_TIERS = ["cloud", "web", "ollama", "none"];
export const TIER_LABELS = {
  cloud: "云端大模型（填自己的 API，最准最快）",
  web: "浏览器自带模型（Qwen3.5 2B：首次约 1 GB，较粗、较慢，不花钱）",
  ollama: "本地 Ollama（已经装了 Ollama 的电脑）",
  none: "不用大脑，只出字幕和课件页",
};

export function loadSettings() {
  const s = read(SETTINGS_KEY, {}) || {};
  const b = s.brain || {};
  return {
    language: s.language || "zh",
    brain: {
      engine: WEB_TIERS.includes(b.engine) ? b.engine : "none",
      web_model: b.web_model || DEFAULT_WEB_MODEL,
      ollama_url: b.ollama_url || "http://localhost:11434",
      ollama_model: b.ollama_model || "",
      cloud_url: b.cloud_url || "",
      cloud_key: b.cloud_key || "",
      cloud_model: b.cloud_model || "",
    },
  };
}

export function saveSettings(settings) {
  write(SETTINGS_KEY, settings);
  return settings;
}

/** 按设置造一个大脑。浏览器自带模型要先装载（下载），过程通过 onProgress 报出来；装载失败抛 Error，message 可直接给使用者看。 */
export async function prepareBrain(settings, onProgress = () => {}) {
  const b = settings.brain || {};
  if (b.engine === "web") {
    return loadWebBrain({ modelId: b.web_model || DEFAULT_WEB_MODEL, onProgress });
  }
  if (b.engine === "ollama") return makeBrain("ollama", { url: b.ollama_url, model: b.ollama_model });
  if (b.engine === "cloud") return makeBrain("cloud", { url: b.cloud_url, key: b.cloud_key, model: b.cloud_model });
  return makeBrain("none");
}

/** 上课前检查：各档能不能连上。返回 {engine, ok, message, models?} */
export async function checkBrain(settings) {
  const b = settings.brain || {};
  try {
    if (b.engine === "web") {
      if (!supportsWebGPU()) return { engine: "web", ok: false, message: "这个浏览器或这台电脑不支持 WebGPU，用不了浏览器里的模型。请换新版 Chrome / Edge，或改用云端密钥 / 本地 Ollama。" };
      const info = WEB_MODELS[b.web_model || DEFAULT_WEB_MODEL];
      return { engine: "web", ok: true, message: `已选 ${info ? info.label : b.web_model}（首次约 ${info ? info.download : "1 GB"}，每段约 10–15 秒）。开始上课时装载。` };
    }
    if (b.engine === "ollama") {
      const brain = makeBrain("ollama", { url: b.ollama_url, model: b.ollama_model });
      const [ok, message] = await brain.ping();
      const models = ok ? await brain.models() : [];
      return { engine: "ollama", ok, message, models };
    }
    if (b.engine === "cloud") {
      if (!b.cloud_url || !b.cloud_key) return { engine: "cloud", ok: false, message: "还没有填接口地址或密钥。" };
      const brain = makeBrain("cloud", { url: b.cloud_url, key: b.cloud_key, model: b.cloud_model });
      const [ok, message] = await brain.ping();
      return { engine: "cloud", ok, message, models: ok ? await brain.models() : [] };
    }
    return { engine: "none", ok: false, message: "未使用大脑，只出字幕和课件页" };
  } catch (exc) {
    return { engine: b.engine, ok: false, message: (exc && exc.message) || String(exc) };
  }
}

/* ---------- 课程包 ---------- */
export function listCourses() {
  const all = read(COURSES_KEY, {}) || {};
  return Object.values(all).map((p) => ({ id: p.id, title: p.title, teacher: p.teacher || "", slides: p.slide_count || 0, nodes: p.nodes_count || 0 }));
}

export function saveCourse(pkg) {
  const all = read(COURSES_KEY, {}) || {};
  const count = (items) => items.reduce((n, x) => n + 1 + count(x.children || []), 0);
  all[pkg.id] = { ...pkg, nodes_count: count(pkg.outline || []) };
  write(COURSES_KEY, all);
}

export function deleteCourse(id) {
  const all = read(COURSES_KEY, {}) || {};
  delete all[id];
  write(COURSES_KEY, all);
}

export function validPackage(pkg) {
  const ok = pkg && typeof pkg === "object" && typeof pkg.id === "string" && pkg.id && typeof pkg.title === "string"
    && Array.isArray(pkg.glossary) && Array.isArray(pkg.pages) && (Array.isArray(pkg.outline) || Array.isArray(pkg.nodes));
  if (!ok) throw new Error("这不是课程包文件。课程包是课前从课件生成的 course_package.json，里面有 id、title、outline、glossary、pages。");
  return pkg;
}

/** 页面要用的课程（打平的大纲）。 */
export function packageToCourse(pkg) {
  return coursePublic(makeCourse(pkg));
}

/**
 * 取课程包，返回 {course, pkg}。顺序：地址里 ?pkg= 网址 → 本地保存的 → 给一个空课程并提示打开课程包。
 */
export async function loadCourse(id, params = new URLSearchParams(location.search)) {
  const fromUrl = params.get("pkg");
  if (fromUrl) {
    const res = await fetch(fromUrl);
    if (!res.ok) throw new Error(`课程包下载失败（${res.status}）：${fromUrl}`);
    const pkg = validPackage(await res.json());
    saveCourse(pkg);
    return { course: packageToCourse(pkg), pkg };
  }
  const all = read(COURSES_KEY, {}) || {};
  const pkg = all[id];
  if (pkg) return { course: packageToCourse(pkg), pkg };
  return { course: { id: id || "none", title: "还没有课程包", teacher: "", slide_count: 0, nodes: [], glossary: [], pages: [] }, pkg: null, missing: true };
}

/** 课前准备：打开一个文件。.json 是课程包，直接存起来；PDF / PPTX / DOCX 是课件，在浏览器里生成课程包（规则部分，
 *  不经过大脑）。返回 {pkg, warnings}。onProgress(done, total) 只在读 PDF 时报告读到第几页。 */
export async function addCourseFromFile(file, onProgress = () => {}) {
  if (!/\.json$/i.test(file.name) && !/json/i.test(file.type || "")) {
    const { buildFromFile } = await import("./course_builder.js");
    const { package: pkg, warnings } = await buildFromFile(file, {}, onProgress);
    validPackage(pkg);
    saveCourse(pkg);
    return { pkg, warnings };
  }
  const text = await file.text();
  let pkg;
  try { pkg = JSON.parse(text); } catch (e) { throw new Error("这个文件不是 JSON，读不了。"); }
  validPackage(pkg);
  saveCourse(pkg);
  return { pkg, warnings: [] };
}

/** 课前试一句：拿课程包里的一句解释当“老师说的话”送给大脑，看它能不能整理出结构。返回和本地助手 /api/brain/test 同样的样子。 */
export async function testBrain(pkg, brain, sampleText) {
  const org = new LiveOrganizer(makeCourse(pkg), brain);
  const node = [...org.nodes.values()].find((n) => n.source === "slide" && n.explain) || [...org.nodes.values()][0];
  const text = sampleText || (node && node.explain ? `今天我们讲${node.title}。${node.explain}` : "今天讲分类的基本概念。");
  const t0 = Date.now();
  const [entry, stats] = await brain.think(org.context([{ idx: 0, text }]));
  if (entry === null) return { ok: false, ms: Date.now() - t0, error: (stats && stats.error) || "大脑没有给出结果" };
  return { ok: true, ms: Date.now() - t0, instruction: entry };
}

/* ---------- 上课 ---------- */
/**
 * 开始上课。返回一个会话对象：
 *   { session_id, stop(): Promise<summary>, audioSeconds(): number }
 * @param {{ pkg: object, brain: object, language?: string, emit: (e) => void, onState?: (s: string, m?: string) => void, restore?: object[] }} options
 */
export async function startLive(options) {
  const course = makeCourse(options.pkg);
  const events = [];
  let org;
  const emit = (e) => {
    events.push(e);
    write(sessionKey(course.id), events);
    options.emit(e);
  };
  org = new LiveOrganizer(course, options.brain, { id: `${course.id}-${Date.now()}`, emit });
  if (options.restore && options.restore.length) org.restore(options.restore.filter((e) => e.type === "instruction"));
  org.start();
  const speech = connectSpeech(org, new BrowserSpeech({ lang: speechLang(options.language) }), options.onAudio);
  const ok = await speech.start();
  if (!ok) { org.stop(); throw new Error("没能开始识别（见页面上的提示）"); }
  return {
    session_id: org.id,
    audioSeconds: () => org.audioSeconds,
    stop: async () => {
      speech.stop();
      const summary = await org.stop();
      try { localStorage.removeItem(sessionKey(course.id)); } catch (e) { /* ignore */ }
      return summary;
    },
  };
}

/** 上次没结束就刷新/关掉的课：事件还在，接回来。 */
export function savedSession(courseId) {
  const events = read(sessionKey(courseId), null);
  return Array.isArray(events) && events.length ? events : null;
}

export function clearSession(courseId) {
  try { localStorage.removeItem(sessionKey(courseId)); } catch (e) { /* ignore */ }
}

/* ---------- 课前试麦克风 ---------- */
/** 用浏览器自带识别听几秒，边听边把临时文字报出来，返回听到的文字。 */
export function micTest(seconds = 10, onPartial = () => {}) {
  return new Promise((resolve) => {
    if (!speechSupported()) { resolve({ ok: false, error: "这个浏览器没有自带语音识别，请换 Chrome、Edge 或 Safari。" }); return; }
    const parts = [];
    let partial = "", done = false, failure = "";
    const speech = new BrowserSpeech({
      lang: langFromSettings(),
      onFinal: (r) => parts.push(r.text),
      onPartial: (t) => { partial = t; onPartial(t); },
      onState: (state, message) => { if (state === "error") failure = message || "识别出错"; },
    });
    const finish = () => {
      if (done) return;
      done = true;
      speech.stop();
      if (failure) resolve({ ok: false, error: failure });
      else resolve({ ok: true, text: (parts.join("") + " " + partial).trim() });
    };
    speech.start().then((started) => { if (!started) finish(); });
    setTimeout(finish, seconds * 1000);
  });
}

export const langFromSettings = () => speechLang(loadSettings().language);

/** 课程语言 → 浏览器自带识别用的语言代码（粤语用香港的识别）。 */
export const speechLang = (language) => ((language || "zh").startsWith("en") ? "en-US" : language === "yue" ? "zh-HK" : "zh-CN");
