/* 课堂实时导图 · 页面逻辑
 *
 * 两种模式，执行“改动指令”的部分是同一套：
 *   上课  麦克风声音 → 本地程序边听边整理 → 指令实时推送过来 → 页面增量执行
 *   回放  回放计划由本地程序提前算好，这里只负责按时间把指令一条条执行
 */
(async function () {
  "use strict";

  const CHARS_PER_SEC = 220 / 60; // 估算语速：每分钟 220 字，只用于回放计时
  const LAG_RATIO = 0.8;          // 一段话说到 80% 时结构才更新，模拟真实延迟
  const CAPTION_KEEP = 8;         // 字幕区最多显示几句
  const RELATION_KEEP = 8;        // 关系链最多显示几条

  const $ = (sel) => document.querySelector(sel);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
  const fmt = (sec) => {
    const s = Math.max(0, Math.floor(sec));
    return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
  };
  const textWidth = (s) => {
    let w = 0;
    for (const ch of s) w += ch.charCodeAt(0) > 255 ? 13 : 7.5;
    return w;
  };

  const courseId = new URLSearchParams(location.search).get("course") || "cds701-lec3";
  // 先探一下这台电脑上有没有本地助手在跑。没有就是“网页版”：课程包、设置、识别、整理全在浏览器里完成（core/web-mode.js）
  const helper = await (async () => {
    try {
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), 1500);
      const res = await fetch("api/settings", { signal: ctrl.signal, cache: "no-store" });
      clearTimeout(timer);
      return res.ok;
    } catch (err) { return false; }
  })();
  const web = helper ? null : await import("./core/web-mode.js");
  const webLoaded = helper ? null : await web.loadCourse(courseId);   // 网页版：课程包在浏览器里
  async function getJson(path) {
    const res = await fetch(`${path}?id=${encodeURIComponent(courseId)}`);
    if (!res.ok) throw new Error((await res.json()).error || res.statusText);
    return res.json();
  }
  const course = helper ? await getJson("api/course") : webLoaded.course;
  // 回放只有课前整理过转写的课才有；没有的课只能上课用（回放由本地程序提前算好，网页版没有）
  const replay = helper ? await fetch(`api/replay?id=${encodeURIComponent(courseId)}`).then((r) => (r.ok ? r.json() : null)).catch(() => null) : null;

  /* ---------- 状态 ---------- */
  const state = {
    nodes: new Map(),
    top: [],
    current: null,
    point: "",
    newTerms: [],
    seenTerms: new Set(),
    relations: [],
    slide: null,
    applied: 0,
    view: "outline",
    userOpen: new Map(),
    marks: [],
    freshRelations: 0,
  };

  const segments = replay ? replay.segments : [];
  const rowByIdx = new Map();
  const timeline = [];
  let acc = 0;
  for (const seg of segments) {
    const chars = seg.rows.reduce((n, r) => n + r.raw.length, 0);
    const dur = Math.max(2, chars / CHARS_PER_SEC);
    let c = 0;
    const reveals = seg.rows.map((r) => {
      const at = acc + c / CHARS_PER_SEC;
      c += r.raw.length;
      rowByIdx.set(r.idx, r);
      return at;
    });
    timeline.push({ start: acc, dur, instr: acc + dur * LAG_RATIO, reveals });
    acc += dur;
  }
  const TOTAL = acc;
  const sentenceTime = (idx) => {
    for (let i = segments.length - 1; i >= 0; i--) {
      const pos = segments[i].rows.findIndex((r) => r.idx === idx);
      if (pos >= 0) return timeline[i].reveals[pos];
    }
    return 0;
  };

  function initNodes(withExtra = true) {
    state.nodes = new Map();
    state.top = [];
    for (const n of course.nodes) {
      state.nodes.set(n.id, { ...n, children: [], source: "slide", status: "upcoming" });
    }
    if (withExtra) {
      for (const n of (replay ? replay.extra_nodes : [])) {
        state.nodes.set(n.id, { ...n, pages: null, children: [], source: "speech", status: "idle" });
      }
    }
    for (const node of state.nodes.values()) {
      if (node.parent && state.nodes.has(node.parent)) state.nodes.get(node.parent).children.push(node.id);
      else state.top.push(node.id);
    }
  }

  function buildReplayIndex() {
    rowByIdx.clear();
    for (const seg of segments) for (const r of seg.rows) rowByIdx.set(r.idx, r);
  }

  function resetState() {
    initNodes();
    Object.assign(state, {
      current: null, point: "", newTerms: [], seenTerms: new Set(), relations: [],
      slide: null, applied: 0, freshRelations: 0,
    });
    captionKey = "";
  }

  const nodes = () => state.nodes;
  const visible = (n) => n.source === "slide" || n.status !== "idle";
  const inAside = (n) => {
    for (let p = n; p; p = p.parent ? nodes().get(p.parent) : null) if (p.id === "aside") return true;
    return false;
  };
  const pageLabel = (pages) => {
    if (!pages || !pages.length) return "";
    return pages[0] === pages[pages.length - 1] ? `第 ${pages[0]} 页` : `第 ${pages[0]}–${pages[pages.length - 1]} 页`;
  };
  const pagesOf = (id) => {
    for (let n = nodes().get(id); n; n = n.parent ? nodes().get(n.parent) : null) if (n.pages) return n.pages;
    return null;
  };
  const markOn = (id) => state.marks.find((m) => m.nodeId === id);

  /* ---------- 执行指令 ---------- */
  function setCurrent(id) {
    const prev = state.current;
    if (prev && prev !== id) nodes().get(prev).status = "done";
    const node = nodes().get(id);
    node.status = "current";
    state.current = id;
  }

  function applyInstruction(ins, slide, keepSlide) {
    // 新增的节点先标成“新”；回放里它们是课前预建的，上课里是刚由大脑造出来的
    for (const n of ins.add || []) {
      const node = nodes().get(n.id);
      if (node) node.status = "new";
    }
    if (ins.at && nodes().has(ins.at)) setCurrent(ins.at);
    if (ins.point) state.point = ins.point;
    const fresh = (ins.terms || []).filter((t) => !state.seenTerms.has(t) && course.glossary.some((g) => g.id === t));
    fresh.forEach((t) => state.seenTerms.add(t));
    if (fresh.length) state.newTerms = fresh;
    const rels = (ins.relations || []).filter((r) => r && KIND_LABEL[r.kind] && r.text);
    for (const r of rels) state.relations.push(r);
    state.freshRelations = rels.length;
    if (slide || !keepSlide) state.slide = slide || null;
  }

  function applySegment(seg) {
    applyInstruction(seg.instruction, seg.slide, false);
  }

  function seek(time) {
    t = Math.min(Math.max(0, time), TOTAL);
    if (state.applied > 0 && t < timeline[state.applied - 1].instr) resetState();
    while (state.applied < segments.length && timeline[state.applied].instr <= t) {
      applySegment(segments[state.applied]);
      state.applied += 1;
    }
    renderAll();
  }

  /* ---------- 播放 ---------- */
  let t = 0, playing = false, lastTs = null, captionKey = "", endedShown = false;
  const speed = () => Number($("#speed").value) || 1;

  function tick(ts) {
    if (!playing) return;
    if (lastTs !== null) t += ((ts - lastTs) / 1000) * speed();
    lastTs = ts;
    if (t >= TOTAL) { t = TOTAL; setPlaying(false); }
    seek(t);
    if (playing) requestAnimationFrame(tick);
  }

  function setPlaying(on) {
    playing = on;
    lastTs = null;
    $("#btn-play").textContent = on ? "暂停" : (t >= TOTAL ? "重新播放" : "播放");
    if (on) {
      if (t >= TOTAL) seek(0);
      lastTs = null;
      requestAnimationFrame(tick);
    }
  }

  /* ---------- 渲染 ---------- */
  function touchedSet() {
    // 有进展的节点及其所有祖先：用于给章节上色、决定导图里展开哪些章节
    const touched = new Set();
    for (const n of nodes().values()) {
      if (n.status !== "upcoming" && n.status !== "idle") {
        for (let p = n.parent; p; p = nodes().get(p).parent) touched.add(p);
      }
    }
    return touched;
  }

  function isOpen(node, ancestors) {
    if (state.userOpen.has(node.id)) return state.userOpen.get(node.id);
    // 刚新增、还没讲到的子节点要让人看见，所以父节点自动展开
    if (node.children.some((k) => nodes().get(k).status === "new")) return true;
    return ancestors.has(node.id) || node.id === state.current;
  }

  function renderTree() {
    const ancestors = new Set();
    for (let p = state.current; p; p = nodes().get(p).parent ? nodes().get(p).parent : null) {
      if (nodes().get(p).parent) ancestors.add(nodes().get(p).parent);
    }
    const touched = touchedSet();
    const out = [];
    const walk = (id, depth) => {
      const n = nodes().get(id);
      const kids = n.children.map((k) => nodes().get(k)).filter(visible);
      const open = isOpen(n, ancestors);
      let cls = `node d${depth} st-${n.status === "upcoming" ? (touched.has(id) ? "touched" : "upcoming") : n.status}`;
      if (n.source === "speech") cls += " src-speech";
      if (inAside(n)) cls += " is-aside";
      const mark = markOn(id);
      const asideTag = n.source === "speech" && inAside(n) && depth === 1 ? '<span class="flag aside">插话</span>' : "";
      const markTag = mark ? `<span class="flag ${mark.type}">${mark.type === "key" ? "重点" : "没听懂"}</span>` : "";
      const pg = n.source === "slide" && depth === 1 && n.pages ? `<span class="pg">${pageLabel(n.pages)}</span>` : "";
      out.push(
        `<div class="${cls}" data-id="${esc(id)}">` +
        `<button class="tw" data-tw="${esc(id)}" aria-label="展开或收起">${kids.length ? (open ? "▾" : "▸") : "·"}</button>` +
        `<span class="nt">${esc(n.title)}</span>${asideTag}${markTag}${pg}</div>`
      );
      if (open) kids.forEach((k) => walk(k.id, depth + 1));
    };
    state.top.forEach((id) => walk(id, 0));
    $("#tree").innerHTML = out.join("");
    const cur = $("#tree .st-current");
    if (cur) cur.scrollIntoView({ block: "nearest" });
  }

  function renderMindmap() {
    // 导图里，讲过的章节全部展开，让人看到已经长出来的整体结构
    const touched = touchedSet();
    const openMap = (n) => state.userOpen.has(n.id) ? state.userOpen.get(n.id)
      : (touched.has(n.id) || n.status === "current");
    const items = [], links = [];
    let leaves = 0;
    const layout = (n, depth) => {
      const kids = openMap(n) ? n.children.map((k) => nodes().get(k)).filter(visible) : [];
      let title = n.title;
      // 导图里用短标签，放不下的截断，点开节点能看全文
      if (textWidth(title) > 146) {
        while (title.length > 4 && textWidth(title) > 132) title = title.slice(0, -1);
        title += "…";
      }
      const item = { n, depth, title, w: Math.min(170, textWidth(title) + 24) };
      if (!kids.length) {
        item.y = leaves++;
      } else {
        let sum = 0;
        for (const k of kids) {
          links.push([n.id, k.id]);
          sum += layout(k, depth + 1);
        }
        item.y = sum / kids.length;
      }
      items.push(item);
      return item.y;
    };
    state.top.forEach((id) => layout(nodes().get(id), 0));

    const GAP_X = 44, GAP_Y = 10, H = 30, M = 16;
    // 每一层按该层最宽的节点留位置，避免上下层文字重叠
    const widthsByDepth = [];
    for (const it of items) widthsByDepth[it.depth] = Math.max(widthsByDepth[it.depth] || 0, it.w);
    const pos = new Map();
    for (const it of items) {
      it.x = M + widthsByDepth.slice(0, it.depth).reduce((s, w) => s + w + GAP_X, 0);
      it.px = 20 + it.y * (H + GAP_Y);
      pos.set(it.n.id, it);
    }
    const svgW = M + widthsByDepth.reduce((s, w) => s + w + GAP_X, 0);
    const svgH = 20 + leaves * (H + GAP_Y) + M;

    const parts = [];
    for (const [a, b] of links) {
      const p = pos.get(a), q = pos.get(b);
      const x0 = p.x + p.w, y0 = p.px + H / 2, x1 = q.x, y1 = q.px + H / 2;
      parts.push(`<path class="mm-link" d="M${x0} ${y0} C${x0 + GAP_X / 2} ${y0} ${x1 - GAP_X / 2} ${y1} ${x1} ${y1}"/>`);
    }
    for (const it of items) {
      const n = it.n;
      let cls = `mm-node st-${n.status === "upcoming" ? (touched.has(n.id) ? "touched" : "upcoming") : n.status}`;
      if (n.source === "speech") cls += " src-speech";
      const mark = markOn(n.id);
      const rx = inAside(n) ? 16 : 8;
      parts.push(
        `<g class="${cls}" data-id="${esc(n.id)}">` +
        `<rect x="${it.x}" y="${it.px}" width="${it.w}" height="${H}" rx="${rx}"/>` +
        `<text x="${it.x + 12}" y="${it.px + H / 2}">${esc(it.title)}${mark ? (mark.type === "key" ? " ★" : " ?") : ""}</text>` +
        `</g>`
      );
    }
    const svg = $("#mindmap");
    svg.setAttribute("viewBox", `0 0 ${svgW} ${svgH}`);
    svg.setAttribute("width", svgW);
    svg.setAttribute("height", svgH);
    svg.innerHTML = parts.join("");
    const cur = svg.querySelector(".st-current");
    if (cur) cur.scrollIntoView({ block: "nearest", inline: "nearest" });
  }

  function renderPoint() {
    const el = $("#point");
    el.textContent = state.point || "还没有开始。";
    el.classList.toggle("muted", !state.point);
    el.classList.remove("fresh");
    void el.offsetWidth;
    if (state.point) el.classList.add("fresh");

    const card = $("#term-card");
    card.hidden = state.newTerms.length === 0;
    $("#term-list").innerHTML = state.newTerms.map((id) => {
      const term = course.glossary.find((g) => g.id === id) || { zh: id, en: "", gloss: "" };
      return `<div class="term-item"><div class="term-name">${esc(term.zh)}${term.en ? `<small>${esc(term.en)}</small>` : ""}</div>` +
        `<div class="term-gloss">${esc(term.gloss)}</div></div>`;
    }).join("");
  }

  const KIND_LABEL = { cause: "因果", contrast: "对比", step: "步骤" };
  function renderRelations() {
    const shown = state.relations.slice(-RELATION_KEEP);
    const start = state.relations.length - shown.length;
    $("#relations").classList.toggle("muted", !shown.length);
    $("#relations").innerHTML = shown.length
      ? shown.map((r, i) =>
        `<span class="rel ${r.kind}${i + start >= state.relations.length - state.freshRelations ? " fresh" : ""}">` +
        `<span class="k">${KIND_LABEL[r.kind] || r.kind}</span>${esc(r.text)}</span>`).join("")
      : "还没有。";
  }

  function renderCaptions() {
    if (isLive()) { renderLiveCaptions(); return; }
    let k = -1;
    for (let i = 0; i < timeline.length; i++) if (timeline[i].start <= t) k = i; else break;
    const shown = [];
    for (let i = Math.max(0, k - 2); i <= k && i < segments.length; i++) {
      segments[i].rows.forEach((r, j) => {
        if (t > 0 && timeline[i].reveals[j] <= t) shown.push({ r, seg: i, j });
      });
    }
    const keep = shown.slice(-CAPTION_KEEP);
    const key = keep.map((x) => x.r.idx).join(",") + "|" + (t >= TOTAL);
    $("#captions").classList.toggle("muted", !keep.length);
    if (key === captionKey) return;
    captionKey = key;
    const last = shown[shown.length - 1];
    $("#captions").innerHTML = keep.length ? keep.map(({ r }) => {
      const isLast = !!last && last.r.idx === r.idx;
      const body = r.parts.map((p) => p.fix
        ? `<span class="fix" title="原转写：${esc(p.fix)}">${esc(p.t)}</span>` : esc(p.t)).join("");
      return `<p class="cap${isLast ? " cur" : ""}">${body}</p>`;
    }).join("") : (t >= TOTAL ? "回放结束。" : "点上方“播放”开始回放。");
    const box = $("#captions");
    box.scrollTop = box.scrollHeight;
  }

  function renderSlide() {
    const no = $("#slide-no"), how = $("#slide-how"), img = $("#slide-thumb");
    const s = state.slide;
    if (!s) {
      no.textContent = "—";
      how.textContent = "";
      img.hidden = true;
      return;
    }
    no.textContent = `第 ${s.page} 页`;
    how.textContent = s.source === "content" ? "按内容匹配" : "按大纲位置推断";
    const src = `slides/${encodeURIComponent(courseId)}/p${String(s.page).padStart(2, "0")}.png`;
    if (!helper) { img.hidden = true; return; }
    if (img.getAttribute("src") !== src) img.src = src;
    img.hidden = false;
  }

  function renderMarks() {
    const ul = $("#marks");
    ul.classList.toggle("muted", !state.marks.length);
    ul.innerHTML = state.marks.length
      ? state.marks.map((m, i) =>
        `<li data-i="${i}"><span class="mk ${m.type}">${m.type === "key" ? "重点" : "没听懂"}</span>` +
        `<span class="time">${esc(m.time)}</span><span class="txt" title="${esc(m.text)}">${esc(m.label)}</span>` +
        `<button class="del" data-del="${i}" aria-label="删除">删除</button></li>`).join("")
      : "<li>还没有标记。</li>";
  }

  function renderAll() {
    if (state.view === "outline") renderTree(); else renderMindmap();
    renderPoint();
    renderRelations();
    renderCaptions();
    renderSlide();
    if (isLive()) {
      $("#live-clock").textContent = fmt(live.audioSeconds);
      return;
    }
    $("#clock").textContent = fmt(t);
    $("#clock-total").textContent = fmt(TOTAL);
    $("#progress").value = Math.round((t / TOTAL) * 1000);
    if (t >= TOTAL && !endedShown && state.applied) { endedShown = true; showEnd(); }
    if (t < TOTAL) endedShown = false;
  }

  /* ---------- 解释面板 ---------- */
  let drawerId = null;
  function openDrawer(id) {
    const n = nodes().get(id);
    if (!n) return;
    drawerId = id;
    $("#drawer-src").textContent = (n.source === "speech" ? "课上新增" : "来自课件") +
      (inAside(n) ? " · 课堂插话" : "");
    $("#drawer-title").textContent = n.title;
    let explain = n.explain;
    if (!explain) {
      const term = course.glossary.find((g) => g.zh === n.title || g.en === n.title);
      explain = term ? term.gloss : "";
    }
    $("#drawer-explain").textContent = explain || "课件里没有这个节点的解释，可以看下面的老师原话。";
    $("#drawer-explain").classList.toggle("muted", !explain);

    const pages = pagesOf(id);
    const sec = $("#drawer-pages-section");
    if (pages) {
      const range = [];
      for (let p = pages[0]; p <= pages[pages.length - 1]; p++) range.push(p);
      $("#drawer-pages").innerHTML = range.map((p) => {
        const page = course.pages.find((x) => x.n === p);
        if (!page || !page.points.length) return "";
        return `<div class="page-block"><b>课件第 ${p} 页 · ${esc(page.title)}</b>` +
          `<ul>${page.points.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>`;
      }).join("");
      sec.hidden = false;
    } else sec.hidden = true;

    const idxs = isLive() ? (live.nodeRows.get(id) || []) : ((replay && replay.node_sentences[id]) || []);
    const ssec = $("#drawer-speech-section");
    ssec.hidden = idxs.length === 0;
    $("#drawer-speech").innerHTML = idxs.map((i) => {
      const r = rowByIdx.get(i);
      if (!r) return "";
      return `<div class="speech-line">${r.parts.map((p) => p.fix
        ? `<span class="fix" title="原转写：${esc(p.fix)}">${esc(p.t)}</span>` : esc(p.t)).join("")}</div>`;
    }).join("");
    $("#drawer").hidden = false;
  }

  function showEnd() {
    let stats;
    if (isLive()) {
      const s = live.summary || {};
      stats = [
        ["上课时长", fmt(s.audio_seconds ?? live.audioSeconds)],
        ["识别出的话", `${s.sentences ?? live.rows.length} 句`],
        ["大脑整理", `${s.instructions ?? 0} 次，课上新增 ${s.nodes_added ?? 0} 个节点`],
        ["出现过的术语", `${state.seenTerms.size} 个`],
        ["关系链", `${state.relations.length} 条`],
        ["我的标记", `${state.marks.length} 个`],
      ];
    } else {
      const added = replay ? replay.extra_nodes.length : 0;
      stats = [
        ["回放时长（估算）", fmt(TOTAL)],
        ["大纲节点", `${state.nodes.size - added} 个来自课件，${added} 个课上新增`],
        ["出现过的术语", `${state.seenTerms.size} 个`],
        ["关系链", `${state.relations.length} 条`],
        ["我的标记", `${state.marks.length} 个`],
      ];
    }
    $("#end-stats").innerHTML = stats.map(([k, v]) => `<li><span>${k}</span><b>${esc(v)}</b></li>`).join("");
    $("#end-restart").hidden = isLive();
    $("#end-panel").hidden = false;
  }

  /* ---------- 标记 ---------- */
  const replayStoreKey = `lecture-marks:${course.id}`;
  let storeKey = replayStoreKey;      // 回放和每一节实时课各存各的
  const now = new Date();
  const sessionId = [now.getFullYear(), now.getMonth() + 1, now.getDate(), now.getHours(), now.getMinutes()]
    .map((x) => String(x).padStart(2, "0")).join("");
  let saveTimer = null;
  function loadMarks(key, remote) {
    let marks = [];
    try {
      const saved = JSON.parse(localStorage.getItem(key) || "[]");
      if (Array.isArray(saved)) marks = saved;
    } catch (err) { marks = []; }
    // 接回正在进行的课时，标记以本地程序存的为准（可能是另一个窗口记的）
    if (remote && live.session && helper) {
      fetch(`api/marks?course=${encodeURIComponent(courseId)}&session=${encodeURIComponent(live.session)}`)
        .then((r) => r.json())
        .then((d) => { if (Array.isArray(d.marks) && d.marks.length) { state.marks = d.marks; renderMarks(); } })
        .catch(() => {});
    }
    state.marks = marks;
  }
  function persistMarks() {
    localStorage.setItem(storeKey, JSON.stringify(state.marks));
    if (!helper) return;
    clearTimeout(saveTimer);
    saveTimer = setTimeout(async () => {
      try {
        await fetch("api/marks", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ course: courseId, session: isLive() ? (live.session || sessionId) : sessionId, marks: state.marks }),
        });
      } catch (err) { console.warn("标记未能保存到文件", err); }
    }, 600);
  }
  function addMark(type, nodeId, idx) {
    const node = nodeId || state.current;
    const row = rowByIdx.get(idx);
    const label = node ? nodes().get(node).title : "";
    const at = isLive() ? live.audioSeconds : t;
    state.marks.push({
      type, nodeId: node || null, label: row ? `${label ? label + "：" : ""}${row.raw.slice(0, 40)}${row.raw.length > 40 ? "…" : ""}` : label,
      time: fmt(at), t: at, sentenceIdx: row ? row.idx : null, text: row ? row.raw : "",
    });
    persistMarks();
    renderMarks();
    if (state.view === "outline") renderTree(); else renderMindmap();
  }

  /* ---------- 事件 ---------- */
  $("#btn-play").addEventListener("click", () => setPlaying(!playing));
  $("#progress").addEventListener("input", (e) => { setPlaying(false); seek((Number(e.target.value) / 1000) * TOTAL); });
  document.addEventListener("keydown", (e) => {
    if (e.code === "Space" && !isLive() && !/INPUT|SELECT|TEXTAREA|BUTTON/.test(e.target.tagName)) {
      e.preventDefault();
      setPlaying(!playing);
    }
  });

  function setView(view) {
    state.view = view === "mindmap" ? "mindmap" : "outline";
    $("#tree").hidden = state.view !== "outline";
    $("#mindmap-wrap").hidden = state.view !== "mindmap";
    document.body.classList.toggle("view-mindmap", state.view === "mindmap");
    $("#btn-view").textContent = state.view === "outline" ? "导图视图" : "大纲视图";
    $("#outline-title").firstChild.textContent = state.view === "outline" ? "课程大纲 " : "课堂导图 ";
    if (state.view === "outline") renderTree(); else renderMindmap();
  }

  $("#btn-view").addEventListener("click", () => setView(state.view === "outline" ? "mindmap" : "outline"));

  $("#tree").addEventListener("click", (e) => {
    const tw = e.target.closest("[data-tw]");
    if (tw) {
      const id = tw.dataset.tw;
      state.userOpen.set(id, tw.textContent !== "▾");
      renderTree();
      return;
    }
    const row = e.target.closest("[data-id]");
    if (row) openDrawer(row.dataset.id);
  });
  $("#mindmap").addEventListener("click", (e) => {
    const g = e.target.closest("[data-id]");
    if (g) openDrawer(g.dataset.id);
  });

  $("#drawer-close").addEventListener("click", () => { $("#drawer").hidden = true; });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("#drawer").hidden = true; });
  $("#drawer-mark-key").addEventListener("click", () => addMark("key", drawerId, null));
  $("#drawer-mark-confused").addEventListener("click", () => addMark("confused", drawerId, null));

  $("#mark-key").addEventListener("click", () => addMark("key", null, isLive() ? lastLiveIdx() : lastRevealedIdx()));
  $("#mark-confused").addEventListener("click", () => addMark("confused", null, isLive() ? lastLiveIdx() : lastRevealedIdx()));
  $("#marks").addEventListener("click", (e) => {
    const del = e.target.closest("[data-del]");
    if (del) {
      state.marks.splice(Number(del.dataset.del), 1);
      persistMarks(); renderMarks(); renderTree();
      return;
    }
    const li = e.target.closest("li[data-i]");
    if (!li) return;
    const mark = state.marks[Number(li.dataset.i)];
    if (!mark) return;
    // 回放里点标记跳到那一刻；上课时课还在进行，改为打开它记的那个节点
    if (isLive()) { if (mark.nodeId && nodes().has(mark.nodeId)) openDrawer(mark.nodeId); return; }
    setPlaying(false); seek(mark.t);
  });

  function lastRevealedIdx() {
    let idx = null;
    for (let i = 0; i < timeline.length && timeline[i].start <= t; i++) {
      for (let j = 0; j < segments[i].rows.length; j++) if (t > 0 && timeline[i].reveals[j] <= t) idx = segments[i].rows[j].idx;
    }
    return idx;
  }
  const lastLiveIdx = () => (live.rows.length ? live.rows[live.rows.length - 1].idx : null);

  $("#slide-chip").addEventListener("click", () => {
    const s = state.slide;
    if (!s) return;
    const page = course.pages.find((p) => p.n === s.page) || { title: "", points: [] };
    $("#modal-title").textContent = `课件第 ${s.page} 页 · ${page.title}（${s.source === "content" ? "按内容匹配" : "按大纲位置推断"}）`;
    const src = `slides/${encodeURIComponent(courseId)}/p${String(s.page).padStart(2, "0")}.png`;
    $("#modal-img").hidden = !helper;
    if (helper) $("#modal-img").src = src;
    $("#modal-points").innerHTML = page.points.map((x) => `<li>${esc(x)}</li>`).join("");
    $("#modal").hidden = false;
  });
  $("#modal-close").addEventListener("click", () => { $("#modal").hidden = true; });
  $("#modal").addEventListener("click", (e) => { if (e.target === e.currentTarget) $("#modal").hidden = true; });

  $("#btn-end").addEventListener("click", () => {
    if (!isLive()) { showEnd(); return; }
    // 上课中误触会很麻烦，所以要点两次：第一次只是确认
    if (!live.running) { stopLive(); return; }
    if (!endArmed) {
      endArmed = true;
      $("#btn-end").textContent = "再点一次确认结束";
      setTimeout(() => { endArmed = false; if (isLive() && live.running) $("#btn-end").textContent = "结束上课"; }, 3000);
      return;
    }
    endArmed = false;
    stopLive();
  });
  $("#end-close").addEventListener("click", () => { $("#end-panel").hidden = true; });
  $("#end-restart").addEventListener("click", () => {
    $("#end-panel").hidden = true;
    setPlaying(false); seek(0); setPlaying(true);
  });

  window.addEventListener("beforeunload", (e) => {
    if (isLive() ? live.running : (t > 0 && t < TOTAL)) { e.preventDefault(); e.returnValue = ""; }
  });

  /* ---------- 实时模式 ---------- */
  const live = {
    mode: "replay", running: false, session: null, summary: null, events: [], since: 0,
    rows: [], nodeRows: new Map(), es: null, mic: null, resample: null, audioSeconds: 0, partial: "", web: null,
    brainMiss: 0, brainError: "", status: "idle", message: "还没开始。", levelDb: -90, lastAudioAt: 0, quietSince: null,
    chunks: [], bufLen: 0, queue: [], sending: false, failed: 0,
  };
  const check = { data: null, mic: { state: "unknown", text: "未测试" } };
  let micTest = null, endArmed = false;
  const isLive = () => live.mode === "live";
  const liveStoreKey = () => (live.session ? `${replayStoreKey}:${live.session}` : `${replayStoreKey}:live`);

  function toast(message, ms = 4200) {
    const el = $("#toast");
    el.textContent = message;
    el.hidden = false;
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => { el.hidden = true; }, ms);
  }

  async function api(method, path, body) {
    const res = await fetch(path, {
      method, headers: { "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.ok === false) throw new Error(data.error || `请求失败（${res.status}）`);
    return data;
  }

  function micMessage(err) {
    const name = err && err.name;
    if (name === "NotAllowedError" || name === "SecurityError") return "麦克风权限被拒绝。请在浏览器地址栏的权限设置里允许麦克风，然后再试一次。";
    if (name === "NotFoundError" || name === "OverconstrainedError") return "没有找到可用的麦克风。请插上或选中一个麦克风后再试。";
    if (name === "NotReadableError") return "麦克风被其他程序占用了。请关掉正在录音的程序（会议软件、录音机等）再试。";
    return String((err && err.message) || err || "麦克风不可用");
  }

  function makeResampler(fromRate) {
    // 把浏览器给的采样率降到 16000：每个输出取样窗口内几个采样的平均
    const step = fromRate / 16000;
    let carry = new Float32Array(0), pos = 0;
    return (input) => {
      const data = carry.length ? concatFloat(carry, input) : input;
      const out = new Float32Array(Math.max(0, Math.floor((data.length - pos) / step)));
      for (let k = 0; k < out.length; k++) {
        const i0 = Math.floor(pos + k * step), i1 = Math.max(i0 + 1, Math.floor(pos + (k + 1) * step));
        let sum = 0;
        for (let i = i0; i < i1; i++) sum += data[i];
        out[k] = sum / (i1 - i0);
      }
      const used = out.length * step;
      const consumed = Math.floor(used);
      carry = data.slice(consumed);
      pos = used - consumed;
      return out;
    };
  }

  const concatFloat = (a, b) => {
    const out = new Float32Array(a.length + b.length);
    out.set(a, 0); out.set(b, a.length);
    return out;
  };
  const toInt16 = (chunksList) => {
    const total = chunksList.reduce((n, c) => n + c.length, 0);
    const buf = new ArrayBuffer(total * 2), view = new DataView(buf);
    let o = 0;
    for (const c of chunksList) {
      for (let i = 0; i < c.length; i++, o += 2) view.setInt16(o, Math.max(-32768, Math.min(32767, Math.round(c[i] * 32767))), true);
    }
    return buf;
  };

  async function ensureMic() {
    if (live.mic) { await live.mic.ctx.resume(); return live.mic; }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      throw new Error("这个浏览器不支持录音，请改用 Chrome、Edge 或 Safari");
    }
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: { ideal: 1 } },
      });
    } catch (err) {
      throw new Error(micMessage(err));
    }
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    await ctx.resume();
    const src = ctx.createMediaStreamSource(stream);
    const sink = ctx.createMediaStreamDestination();
    let node = null;
    if (ctx.audioWorklet) {
      try {
        await ctx.audioWorklet.addModule("capture-worklet.js");
        node = new AudioWorkletNode(ctx, "capture-processor");
        node.port.onmessage = (e) => onAudio(e.data);
      } catch (err) { node = null; console.warn("采音模块加载失败，改用兼容方式", err); }
    }
    if (!node) {
      node = ctx.createScriptProcessor(4096, 1, 1);
      node.onaudioprocess = (e) => onAudio(e.inputBuffer.getChannelData(0));
    }
    src.connect(node);
    node.connect(sink);
    live.mic = { stream, ctx, node };
    live.resample = makeResampler(ctx.sampleRate);
    return live.mic;
  }

  function releaseMic() {
    if (!live.mic) return;
    for (const track of live.mic.stream.getTracks()) track.stop();
    live.mic.ctx.close().catch(() => {});
    live.mic = null;
    live.chunks = []; live.bufLen = 0;
    live.levelDb = -90; live.quietSince = null;
    $("#vu-bar").style.width = "0%";
    $("#vu-big").style.width = "0%";
  }

  function onAudio(input) {
    // 音量表：让上课的人一眼看出麦克风有没有在收音
    let sum = 0;
    for (let i = 0; i < input.length; i++) sum += input[i] * input[i];
    live.levelDb = 20 * Math.log10(Math.sqrt(sum / input.length) + 1e-9);
    live.lastAudioAt = performance.now();
    const samples = live.resample(input);
    if (micTest) {
      micTest.chunks.push(samples);
      micTest.seconds += samples.length / 16000;
      $("#mic-timer").textContent = `${micTest.seconds.toFixed(1)} s`;
      if (micTest.seconds >= 20) micTestStop();
      return;
    }
    if (!live.running) return;
    if (!helper) { live.audioSeconds += samples.length / 16000; return; }   // 网页版：计时不靠识别结果，按麦克风实际时长走
    // 每 0.5 秒攒成一块送给本地程序
    live.chunks.push(samples);
    live.bufLen += samples.length;
    if (live.bufLen >= 8000) {
      live.audioSeconds += live.bufLen / 16000;
      live.queue.push(toInt16(live.chunks));
      live.chunks = []; live.bufLen = 0;
      if (live.queue.length > 20) { live.queue.splice(0, live.queue.length - 20); live.failed += 1; }
      pump();
    }
  }

  async function pump() {
    if (live.sending) return;
    live.sending = true;
    while (live.queue.length && live.running) {
      const body = live.queue.shift();
      try {
        const res = await fetch("api/live/audio", { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body });
        if (!res.ok) live.failed += 1;
      } catch (err) { live.failed += 1; }
    }
    live.sending = false;
    if (live.failed >= 5 && live.running) {
      live.failed = 0;
      toast("有几段声音没送出去，字幕可能缺一两句。");
    }
  }

  function resetLive() {
    initNodes(false);
    Object.assign(state, { current: null, point: "", newTerms: [], seenTerms: new Set(), relations: [], slide: null, freshRelations: 0 });
    live.rows = []; live.nodeRows = new Map(); live.brainMiss = 0; live.brainError = ""; live.status = "idle"; live.message = "还没开始。";
    rowByIdx.clear();
    captionKey = "";
  }

  function addLiveNode(n) {
    if (!n || !n.id || !n.title) return;
    if (nodes().has(n.id)) return;
    const parent = n.parent && nodes().has(n.parent) ? n.parent : null;
    const node = { id: n.id, title: String(n.title), parent, explain: n.explain || "", pages: null, children: [], source: "speech", status: "new" };
    nodes().set(n.id, node);
    (parent ? nodes().get(parent).children : state.top).push(n.id);
  }

  function handleEvents(events, record = true) {
    let ended = false;
    for (const e of events) {
      if (!e || !e.type) continue;
      if (record) live.events.push(e);
      if (e.type === "sentence") {
        live.rows.push(e);
        rowByIdx.set(e.idx, e);
      } else if (e.type === "instruction") {
        const ins = e.instruction || {};
        for (const n of ins.add || []) addLiveNode(n);
        applyInstruction(ins, e.slide, true);
        if (!Array.isArray(e.s)) continue;
        const owners = [...(ins.add || []).map((n) => n && n.id), ins.at].filter((id) => id && nodes().has(id));
        for (let i = e.s[0]; i <= e.s[1]; i++) {
          for (const id of owners) {
            if (!live.nodeRows.has(id)) live.nodeRows.set(id, []);
            live.nodeRows.get(id).push(i);
          }
        }
      } else if (e.type === "unclear") {
        // 这段话没听清：高亮和术语都不动，只在“当前讲解点”里说明
        applyInstruction({ at: null, point: "这段话没听清，暂时判断不了讲到哪里；高亮的仍是上一次确定的位置。", add: [], terms: [], relations: [] }, null, true);
      } else if (e.type === "slide") {
        if (e.slide) state.slide = e.slide;
      } else if (e.type === "brain_error") {
        live.brainMiss += 1;
        live.brainError = (e.message || "").slice(0, 90);
      } else if (e.type === "partial") {
        live.partial = e.text || "";
        if (isLive()) renderLiveCaptions();
        continue;
      } else if (e.type === "asr_error") {
        live.status = "error"; live.message = e.message || "识别出错";
      } else if (e.type === "status") {
        if (e.status === "listening" && live.status === "error") continue;
        live.status = e.status; live.message = e.message || "";
      } else if (e.type === "end") {
        ended = true;
        live.summary = e.summary || live.summary;
      }
    }
    if (ended) finishLive();
    renderLiveStatus();
    if (isLive()) renderAll();
  }

  function renderLiveStatus() {
    const el = $("#live-status");
    let text;
    if (!live.session) text = "还没开始。";
    else if (live.running) {
      text = live.status === "idle" ? "正在连接…" : (live.message || "正在听…");
      const quiet = live.mic && live.quietSince && Date.now() - live.quietSince > 5000;
      if (quiet && live.status === "listening") text = "一直在听，但没有听到声音。请确认麦克风选对了、没有静音。";
      else if (!live.mic) text = "麦克风没有接上。点“继续收音”。";
    } else text = "这节课已结束。";
    if (live.brainMiss) text += `（大脑有 ${live.brainMiss} 段没整理出来${live.brainError ? "：" + live.brainError : ""}）`;
    el.textContent = text;
    el.className = `live-status st-${live.status}`;
  }

  function openEvents() {
    closeEvents();
    live.es = new EventSource(`api/live/events?since=${live.since}`);
    live.es.onmessage = (e) => {
      let ev;
      try { ev = JSON.parse(e.data); } catch (err) { return; }
      live.since += 1;
      handleEvents([ev]);
    };
    live.es.onerror = () => {
      // 浏览器自带的自动重连会从旧位置重发，所以关掉它，自己从最新位置续上
      if (!live.running) return;
      closeEvents();
      setTimeout(() => { if (live.running) openEvents(); }, 1500);
    };
  }
  const closeEvents = () => { if (live.es) { live.es.close(); live.es = null; } };

  function renderLiveButton() {
    const btn = $("#btn-live");
    btn.disabled = live.running && !!live.mic;
    btn.textContent = !live.running ? "开始上课" : (live.mic ? "上课中" : "继续收音");
    btn.classList.toggle("btn-recording", live.running && !!live.mic);
  }

  async function startLive() {
    if (live.running && !live.mic) {
      try { await ensureMic(); renderLiveButton(); toast("麦克风已接回，继续收音。"); }
      catch (err) { toast(err.message); }
      return;
    }
    const btn = $("#btn-live");
    if (!isLive()) setMode("live");
    btn.disabled = true; btn.textContent = "正在启动…";
    if (!helper) { await startLiveWeb(); renderLiveButton(); return; }
    try {
      await ensureMic();
      const res = await api("POST", "api/live/start", { course: courseId });
      live.session = res.session_id; live.since = res.events.length; live.summary = null;
      live.audioSeconds = 0; live.running = true; live.failed = 0; live.quietSince = null;
      state.marks = [];
      live.events = [];
      resetLive();
      handleEvents(res.events);
      openEvents();
      toast("已开始上课。保持这个页面开着，声音只在本机处理。");
    } catch (err) {
      toast(micMessage(err), 6000);
    }
    renderLiveButton();
  }

  function finishLive() {
    live.running = false;
    closeEvents();
    releaseMic();
    renderLiveButton();
    renderLiveStatus();
    showEnd();
  }

  async function stopLive() {
    const btn = $("#btn-end");
    btn.disabled = true; btn.textContent = "正在整理…";
    live.running = false;
    releaseMic();
    closeEvents();
    if (!helper) {
      try { if (live.web) live.summary = await live.web.stop(); }
      catch (err) { toast(`结束时出了点问题：${err.message}`, 6000); }
      btn.disabled = false; btn.textContent = "结束上课";
      renderLiveButton(); renderLiveStatus(); showEnd();
      return;
    }
    try {
      live.summary = await api("POST", "api/live/stop", {});
    } catch (err) {
      toast(`结束时出了点问题：${err.message}`, 6000);
    }
    try {
      // 结束那一刻还在识别、整理的几句，会晚一步才出来，这里补上
      const state = await api("GET", `api/live/state?since=${live.since}`);
      handleEvents(state.events || []);
    } catch (err) { console.warn(err); }
    btn.disabled = false; btn.textContent = "结束上课";
    renderLiveButton();
    renderLiveStatus();
    showEnd();
  }

  /* ---------- 网页版上课（没有本地助手） ---------- */
  async function startLiveWeb() {
    const btn = $("#btn-live");
    if (!webPkg) { toast("还没有课程包，请先上传课件，或打开一份 course_package.json。", 6000); openPicker(); renderLiveButton(); return; }
    try {
      await ensureMic();                       // 只用来显示音量条；识别由浏览器自带识别自己做
    } catch (err) { /* 没有音量条也能上课 */ }
    live.status = "idle"; live.message = "正在准备大脑…"; renderLiveStatus();
    let brain;
    try {
      brain = await web.prepareBrain(web.state.settings, (p) => {
        live.message = `正在装载浏览器模型：${p.text || ""} ${Math.round((p.progress || 0) * 100)}%`; renderLiveStatus();
      });
    } catch (err) {
      live.status = "error"; live.message = ""; renderLiveStatus();
      btn.disabled = false; btn.textContent = "开始上课";
      toast(`大脑没有准备好：${err.message}。可以在“大脑”设置里换一档。`, 8000);
      return;
    }
    resetLive();
    live.events = [];
    const restore = web.savedSession(course.id);
    let session = null;
    try {
      session = await web.startLive({
        pkg: webPkg, brain, language: web.state.settings.language, restore,
        emit: (e) => handleEvents([e]),
      });
      live.web = session; live.session = session.session_id; live.since = 0; live.summary = null;
      live.running = true; live.failed = 0; live.quietSince = null; live.partial = "";
      storeKey = liveStoreKey(); loadMarks(storeKey, false); renderMarks();
      if (restore) { handleEvents(restore); toast("课还在进行，已经接回刷新前的内容。", 5000); }
      else toast("已开始上课。声音由浏览器识别（Chrome 要经代理连谷歌），整理在这台电脑/你选的服务上进行。");
    } catch (err) {
      live.running = false; releaseMic();
      btn.disabled = false; btn.textContent = "开始上课";
      toast(`没能开始：${err.message}`, 6000);
    }
  }

  async function resumeLive() {
    // 上课中途刷新或重新打开页面：把已经发生的内容接回来
    if (!helper) {
      if (isLive()) { renderLiveButton(); renderLiveStatus(); }
      return;
    }
    try {
      const res = await api("GET", "api/live/state?since=0");
      if (!res.session_id) return;
      if (res.running && !isLive()) {
        // 课还在上，就算上次停在回放页，也直接回到上课模式
        setMode("live");
        toast("课还在进行，已回到上课模式。点“继续收音”恢复字幕。", 6000);
      }
      if (!isLive()) return;
      live.session = res.session_id; live.since = (res.events || []).length;
      live.audioSeconds = res.audio_seconds || 0;
      storeKey = liveStoreKey();
      loadMarks(storeKey, true);
      handleEvents(res.events || []);
      live.running = !!res.running;
      if (live.running) openEvents();
      renderLiveButton(); renderLiveStatus(); renderMarks();
    } catch (err) { console.warn(err); }
  }

  setInterval(() => {
    if (!isLive() || !live.mic) return;
    const fresh = performance.now() - live.lastAudioAt < 400;
    const db = fresh ? live.levelDb : -90;
    const width = Math.max(0, Math.min(100, (db + 62) * 2.2));
    const bar = $("#vu-bar");
    bar.style.width = `${width}%`;
    bar.parentElement.classList.toggle("loud", db > -45);
    for (const el of [$("#vu-big")]) { el.style.width = `${width}%`; }
    if (live.running) {
      if (db < -58) { if (!live.quietSince) live.quietSince = Date.now(); }
      else live.quietSince = null;
      if (live.quietSince && Date.now() - live.quietSince > 5000) renderLiveStatus();
    }
  }, 200);

  function renderLiveCaptions() {
    const keep = live.rows.slice(-CAPTION_KEEP);
    const partial = live.running && live.partial ? live.partial : "";
    const key = keep.map((r) => r.idx).join(",") + "|" + partial;
    $("#captions").classList.toggle("muted", !keep.length);
    if (key === captionKey) return;
    captionKey = key;
    const last = keep[keep.length - 1];
    let html;
    if (keep.length) {
      html = keep.map((r) => {
        const body = (r.parts || []).map((p) => p.fix
          ? `<span class="fix" title="原转写：${esc(p.fix)}">${esc(p.t)}</span>` : esc(p.t)).join("");
        return `<p class="cap${r === last && !partial ? " cur" : ""}">${body}</p>`;
      }).join("");
      if (partial) html += `<p class="cap cur partial">${esc(partial)}</p>`;
    } else {
      html = partial ? `<p class="cap cur partial">${esc(partial)}</p>`
        : (live.running ? "正在听，老师开口后字幕会出现在这里。" : "点上方“开始上课”。");
    }
    $("#captions").innerHTML = html;
    const box = $("#captions");
    box.scrollTop = box.scrollHeight;
  }

  /* ---------- 课前检查 ---------- */
  const stripOf = (name) => document.querySelector(`.schip[data-sec="${name}"]`);
  function setChip(name, stateName, text) {
    const el = stripOf(name);
    if (!el) return;
    el.className = `schip ${stateName}`;
    el.querySelector("span").textContent = text;
  }

  async function loadCheck() {
    if (!helper) {
      // 网页版：设备、识别、大脑由浏览器里的模块检查
      web.state.settings = web.loadSettings();
      check.mic = check.mic || { state: "unknown", text: "未测试" };
      const gpu = "gpu" in navigator;
      setChip("device", "", `${navigator.platform || "这台电脑"} · 浏览器版（没有本地助手）${gpu ? "" : " · 不支持 WebGPU"}`);
      setChip("asr", web.speechSupported() ? "ok" : "bad", web.speechSupported() ? "浏览器自带识别（Chrome 要经代理连谷歌）" : "这个浏览器没有自带识别");
      const b = await web.checkBrain(web.state.settings);
      check.webBrain = b;
      setChip("brain", b.ok || b.engine === "none" ? (b.engine === "none" ? "warn" : "ok") : "bad", b.message || "");
      renderStrip();
      return;
    }
    try {
      check.data = await (await fetch("api/settings")).json();
    } catch (err) {
      for (const name of ["device", "asr", "brain"]) setChip(name, "bad", "连不上本地程序");
      return;
    }
    const d = check.data, hw = d.hardware || {}, asr = d.asr || {}, brain = d.brain || {};
    const level = { strong: "ok", good: "ok", ok: "warn", weak: "bad", unknown: "warn" }[hw.level] || "warn";
    setChip("device", level, `${hw.os || "?"} · ${hw.chip || "?"} · ${hw.ram_gb ?? "?"} GB 内存`);
    if (asr.error) setChip("asr", "bad", String(asr.error).slice(0, 80));
    else if (asr.ready) {
      const usable = Array.isArray(hw.usable_models) ? hw.usable_models : [];
      const heavy = usable.length > 0 && !usable.includes(asr.model);
      setChip("asr", heavy ? "warn" : "ok", `${asr.model} 模型已加载（${asr.load_seconds ?? "?"} 秒）`);
    } else if (asr.loading) setChip("asr", "warn", "识别模型加载中…");
    else setChip("asr", "warn", "还没准备好");
    if (brain.engine === "none") setChip("brain", "warn", "未使用大脑，只出字幕和课件页");
    else if (brain.ok) setChip("brain", "ok", brain.message || "已连接");
    else setChip("brain", "bad", brain.message || "没有连上");
    renderStrip();
  }

  function openSetup(section) {
    fillSetup();
    $("#setup").hidden = false;
    const el = section ? $(`#sec-${section}`) : null;
    if (el) el.scrollIntoView({ block: "start", behavior: "smooth" });
  }

  function fillSetupWeb() {
    const s = web.state.settings;
    const b = s.brain;
    const radio = document.querySelector(`input[name="brain"][value="${b.engine}"]`) || document.querySelector('input[name="brain"][value="none"]');
    radio.checked = true;
    $("#brain-url").value = b.ollama_url;
    fillBrainModels({ models: (check.webBrain && check.webBrain.models) || [], model: b.ollama_model });
    presets = web.CLOUD_PRESETS;
    fillCloud({ url: b.cloud_url, model: b.cloud_model, key_set: !!b.cloud_key }, { presets, models: (check.webBrain && check.webBrain.engine === "cloud" && check.webBrain.models) || [] });
    const sel = $("#web-model");
    sel.innerHTML = Object.entries(web.WEB_MODELS).map(([id, m]) => `<option value="${esc(id)}">${esc(m.label || id)}（约 ${esc(m.download)}）</option>`).join("");
    sel.value = b.web_model;
    $("#brain-web-note").textContent = "模型在这台电脑的浏览器里运行，装好后不联网也能用（首次要下载约 1 GB，国内要先开 VPN）。效果比云端大模型粗，每段话要等 10–15 秒。";
    renderBrainPanels();
    $("#asr-status").textContent = web.speechSupported() ? "用浏览器自带的语音识别。Chrome / Edge 需要能连上谷歌（代理开系统代理或 TUN 模式）。" : "这个浏览器没有自带语音识别，请换 Chrome、Edge 或 Safari。";
    const bstat = $("#brain-status");
    bstat.textContent = check.webBrain ? (check.webBrain.message || "") : "";
    bstat.className = check.webBrain && check.webBrain.ok ? "good" : (b.engine === "none" ? "muted" : "bad-text");
  }

  function fillSetup() {
    if (!helper) { fillSetupWeb(); return; }
    const d = check.data;
    if (!d) return;
    const hw = d.hardware || {}, s = d.settings || {}, asr = s.asr || {}, brain = s.brain || {};
    $("#device-line").textContent = `${hw.os || "未知系统"} · ${hw.chip || "未知芯片"} · ${hw.ram_gb ?? "?"} GB 内存`;
    $("#device-advice").textContent = hw.advice || "";
    const usable = Array.isArray(hw.usable_models) ? hw.usable_models : [];
    const labels = { tiny: "tiny（最快，准确率低）", base: "base（快，准确率一般）", small: "small（推荐）", medium: "medium（更准，但吃内存）", "large-v3": "large-v3（最准，约 3 GB，要 8 GB 以上内存）" };
    const modelSel = $("#asr-model");
    modelSel.innerHTML = Object.keys(labels).map((m) =>
      `<option value="${m}"${usable.length && !usable.includes(m) ? " disabled" : ""}>${labels[m]}</option>`).join("");
    modelSel.value = asr.model || "small";
    if (!usable.includes(modelSel.value) && usable.length) modelSel.value = usable.includes("small") ? "small" : usable[0];
    const deviceSel = $("#asr-device");
    deviceSel.value = "cpu";
    deviceSel.querySelector('[value="mps"]').disabled = !hw.apple_silicon;
    if (hw.apple_silicon && asr.device === "mps") deviceSel.value = "mps";
    $("#asr-lang").value = s.language || "zh";
    const chosen = document.querySelector(`input[name="brain"][value="${brain.engine || "ollama"}"]`);
    const radio = chosen && !chosen.disabled ? chosen : document.querySelector('input[name="brain"][value="ollama"]');
    radio.checked = true;
    $("#brain-url").value = brain.url || "http://localhost:11434";
    fillBrainModels(d.brain || {});
    fillCloud(brain, d.brain || {});
    renderBrainPanels();
    const st = d.asr || {}, asrStatus = $("#asr-status");
    asrStatus.textContent = st.ready ? `已加载，用时 ${st.load_seconds} 秒。改了模型后会马上重新加载。` : (st.error || "模型加载中…");
    asrStatus.className = st.ready || st.loading ? "muted" : "bad-text";
    const bstat = $("#brain-status");
    const brainState = d.brain || {};
    bstat.textContent = brainState.message || "";
    bstat.className = brainState.ok ? "good" : (brain.engine === "none" ? "muted" : "bad-text");
  }

  function renderBrainPanels() {
    const engine = (document.querySelector('input[name="brain"]:checked') || {}).value || "ollama";
    $("#brain-ollama").hidden = engine !== "ollama";
    $("#brain-cloud").hidden = engine !== "cloud";
    $("#brain-web").hidden = engine !== "web";
  }

  let presets = {};
  function fillCloud(brain, state) {
    presets = state.presets || presets;
    const sel = $("#cloud-provider");
    const known = Object.entries(presets).find(([, p]) => p.url && p.url === brain.url);
    const current = known ? known[0] : (brain.url ? "custom" : "deepseek");
    if (sel.dataset.built !== JSON.stringify(Object.keys(presets))) {
      sel.innerHTML = Object.entries(presets).map(([id, p]) => `<option value="${esc(id)}">${esc(p.label)}</option>`).join("");
      sel.dataset.built = JSON.stringify(Object.keys(presets));
    }
    sel.value = current;
    $("#cloud-url").value = brain.url || presets[current]?.url || "";
    $("#cloud-model").value = brain.model || "";
    $("#cloud-model").placeholder = `模型名，例如 ${presets[current]?.example || "…"}`;
    $("#cloud-key").value = "";
    $("#cloud-key").placeholder = brain.key_set ? "已保存。不改就保持原样；要换就输入新的" : "在这家服务商的控制台里创建 API Key";
    $("#cloud-clear").hidden = !brain.key_set;
    $("#cloud-model-list").innerHTML = (state.models || []).map((m) => `<option value="${esc(m)}">`).join("");
  }

  function fillBrainModels(brain) {
    const sel = $("#brain-model");
    const names = (brain.models || []).slice();
    const current = brain.model || "";
    if (current && !names.includes(current)) names.unshift(current);
    sel.innerHTML = names.length
      ? names.map((m) => `<option value="${esc(m)}">${esc(m)}</option>`).join("")
      : '<option value="">（没有找到模型）</option>';
    sel.value = current || names[0] || "";
  }

  async function saveSettings(quiet) {
    const note = $("#setup-note");
    const engine = (document.querySelector('input[name="brain"]:checked') || {}).value || (helper ? "ollama" : "none");
    if (!helper) return saveSettingsWeb(quiet, engine);
    const ollama = engine === "ollama", cloud = engine === "cloud";
    const brain = {
      engine, url: ollama ? ($("#brain-url").value.trim() || "http://localhost:11434") : "",
      model: ollama ? $("#brain-model").value : "",
    };
    if (cloud) {
      brain.url = $("#cloud-url").value.trim();
      brain.model = $("#cloud-model").value.trim();
      const typed = $("#cloud-key").value.trim();
      if (typed) brain.key = typed;  // 没输入就表示保持已保存的密钥
    }
    const payload = {
      asr: { engine: "local-whisper", model: $("#asr-model").value, device: $("#asr-device").value },
      language: $("#asr-lang").value,
      brain,
    };
    note.textContent = "正在保存…";
    try {
      await api("POST", "api/settings", payload);
      note.textContent = "已保存。";
      await loadCheck();
      fillSetup();
      if (!quiet) toast("设置已保存。");
      return true;
    } catch (err) {
      note.textContent = `没能保存：${err.message}`;
      if (!quiet) toast(`没能保存：${err.message}`, 6000);
      return false;
    }
  }

  async function saveSettingsWeb(quiet, engine) {
    const note = $("#setup-note");
    const s = web.state.settings;
    const brain = {
      engine, ollama_url: $("#brain-url").value.trim() || "http://localhost:11434", ollama_model: $("#brain-model").value,
      web_model: $("#web-model").value || web.DEFAULT_WEB_MODEL,
      cloud_url: $("#cloud-url").value.trim(), cloud_model: $("#cloud-model").value.trim(),
      cloud_key: $("#cloud-key").value.trim() || s.brain.cloud_key,
    };
    if (engine === "cloud" && brain.cloud_url && brain.cloud_key && !/^https?:\/\//.test(brain.cloud_url)) {
      note.textContent = "接口地址要以 http:// 或 https:// 开头。";
      return false;
    }
    web.state.settings = web.saveSettings({ ...s, brain });
    note.textContent = "已保存在这台浏览器里。";
    await loadCheck();
    fillSetupWeb();
    if (!quiet) toast("设置已保存。");
    return true;
  }

  async function testBrainWeb(engine, out) {
    out.textContent = engine === "web" ? "大脑正在装载并思考，首次要下载模型，之后也要十几秒…" : "大脑正在想，通常要几秒钟…";
    out.className = "muted";
    try {
      const brain = await web.prepareBrain(web.state.settings, (p) => { out.textContent = `正在装载浏览器模型：${Math.round((p.progress || 0) * 100)}%`; });
      const r = await web.testBrain(webPkg, brain);
      const ins = r.instruction || {};
      if (r.ok && ins.at) {
        const at = course.nodes.find((n) => n.id === ins.at);
        out.textContent = `耗时 ${(r.ms / 1000).toFixed(1)} 秒。它把这句讲解归到「${at ? at.title : ins.at}」，` +
          `新增 ${(ins.add || []).length} 个节点，提到 ${(ins.terms || []).length} 个术语、${(ins.relations || []).length} 条关系。`;
        out.className = "good";
      } else {
        out.textContent = `没有整理出结构：${r.error || "大脑没有给出结果"}`;
        out.className = "bad-text";
      }
    } catch (err) {
      out.textContent = `测试失败：${err.message}`;
      out.className = "bad-text";
    }
    $("#brain-test").disabled = false;
  }

  async function refreshBrain() {
    if (!helper) return refreshBrainWeb();
    // 模型列表要按表单里的地址去读，所以先把地址和模型存下来
    const engine = (document.querySelector('input[name="brain"]:checked') || {}).value || "ollama";
    if (engine === "cloud") return refreshCloud();
    if (!(await saveSettings(true))) return;
    $("#brain-status").textContent = "正在读取 Ollama 里的模型…";
    $("#brain-status").className = "muted";
    await loadCheck();
    const b = (check.data && check.data.brain) || {};
    fillBrainModels(b);
    $("#brain-status").textContent = b.message || "";
    $("#brain-status").className = b.ok ? "good" : "bad-text";
  }

  async function refreshCloud() {
    if (!helper) return refreshBrainWeb();
    // 读取列表要用表单里的地址和密钥，所以先保存；模型名可以先空着
    if (!(await saveSettings(true))) return;
    const out = $("#brain-status");
    out.textContent = "正在读取服务商的模型列表…";
    out.className = "muted";
    await loadCheck();
    const b = (check.data && check.data.brain) || {};
    $("#cloud-model-list").innerHTML = (b.models || []).map((m) => `<option value="${esc(m)}">`).join("");
    if (!$("#cloud-model").value && b.models) $("#cloud-model").value = b.models[0];
    out.textContent = b.ok ? (b.models?.length ? `读到 ${b.models.length} 个模型，点“模型”框可以选。` : "服务商不提供模型列表，请照它的控制台填写模型名。") : (b.message || "");
    out.className = b.ok ? "good" : "bad-text";
  }

  async function refreshBrainWeb() {
    // 先按表单保存，再读模型列表
    if (!(await saveSettingsWeb(true, (document.querySelector('input[name="brain"]:checked') || {}).value))) return;
    const out = $("#brain-status");
    const b = check.webBrain || {};
    fillSetupWeb();
    out.textContent = b.ok ? (b.models && b.models.length ? `连上了，读到 ${b.models.length} 个模型，点“模型”框可以选。` : "连上了。服务商不提供模型列表时，请照它的控制台填写模型名。") : (b.message || "没有连上");
    out.className = b.ok ? "good" : "bad-text";
  }

  async function clearCloudKey() {
    if (!helper) {
      web.state.settings = web.saveSettings({ ...web.state.settings, brain: { ...web.state.settings.brain, cloud_key: "" } });
      $("#cloud-key").value = "";
      fillSetupWeb();
      toast("已清除云端密钥。");
      return;
    }
    try {
      await api("POST", "api/settings", { brain: { engine: "cloud", key: "" } });
      $("#cloud-key").value = "";
      await loadCheck();
      fillSetup();
      toast("已清除云端密钥。");
    } catch (err) {
      toast(`没能清除：${err.message}`, 6000);
    }
  }

  async function testBrain() {
    // 测试用的是已经保存的设置，所以先保存
    if (!(await saveSettings(true))) return;
    $("#brain-test").disabled = true;
    const out = $("#brain-result");
    const engine = (document.querySelector('input[name="brain"]:checked') || {}).value || (helper ? "ollama" : "none");
    if (!helper) return testBrainWeb(engine, out);
    out.textContent = engine === "cloud" ? "大脑正在想，通常要几秒钟…" : "大脑正在想，本地模型通常要几秒到几十秒…";
    out.className = "muted";
    try {
      const r = await api("POST", "api/brain/test", {});
      const ins = r.instruction || {};
      if (r.ok && ins.at) {
        const at = course.nodes.find((n) => n.id === ins.at);
        out.textContent = `耗时 ${(r.ms / 1000).toFixed(1)} 秒。它把这句讲解归到「${at ? at.title : ins.at}」，` +
          `新增 ${(ins.add || []).length} 个节点，提到 ${(ins.terms || []).length} 个术语、${(ins.relations || []).length} 条关系。`;
        out.className = "good";
      } else {
        out.textContent = `没有整理出结构：${r.error || "大脑没有给出结果"}`;
        out.className = "bad-text";
      }
    } catch (err) {
      out.textContent = `测试失败：${err.message}`;
      out.className = "bad-text";
    }
    $("#brain-test").disabled = false;
  }

  /* ---------- 麦克风测试 ---------- */
  async function micTestStart() {
    if (live.running) return;
    if (!helper) return micTestWeb();
    try {
      await ensureMic();
    } catch (err) {
      check.mic = { state: "bad", text: "没有权限或没有麦克风" };
      renderStrip();
      toast(err.message, 6000);
      return;
    }
    micTest = { chunks: [], seconds: 0 };
    $("#mic-test").hidden = true;
    $("#mic-stop").hidden = false;
    $("#mic-timer").hidden = false;
    $("#mic-timer").textContent = "0.0 s";
    const out = $("#mic-result");
    out.textContent = "正在录音…现在像上课一样说两三句话。";
    out.className = "";
  }

  async function micTestWeb() {
    const out = $("#mic-result");
    out.textContent = "正在听…现在像上课一样说两三句话（最多听 12 秒）。";
    out.className = "";
    check.mic = { state: "ok", text: "正在测试…" };
    renderStrip();
    const r = await web.micTest(12, (partial) => { out.textContent = `听到：${partial}`; });
    if (r.ok && r.text) {
      check.mic = { state: "ok", text: `可用，识别到 ${r.text.length} 个字` };
      out.textContent = `识别到：${r.text}`;
      out.className = "good";
    } else if (r.ok) {
      check.mic = { state: "warn", text: "没有识别出文字" };
      out.textContent = "没有识别出文字。请离麦克风近一点，或确认代理已经打开（Chrome 的识别要连谷歌），再试一次。";
      out.className = "bad-text";
    } else {
      check.mic = { state: "bad", text: "识别失败" };
      out.textContent = r.error;
      out.className = "bad-text";
    }
    releaseMic();
    renderStrip();
  }

  async function micTestStop() {
    if (!helper) return;
    const test = micTest;
    micTest = null;
    $("#mic-stop").hidden = true;
    $("#mic-timer").hidden = true;
    $("#mic-test").hidden = false;
    const out = $("#mic-result");
    const finish = (text, cls, mic) => {
      out.textContent = text;
      out.className = cls;
      check.mic = mic;
      if (!live.running) releaseMic();
      renderStrip();
    };
    if (!test || test.seconds < 0.5) {
      finish("录得太短。点“测试麦克风”后说两三句话，再点“停止并识别”。", "muted", { state: "unknown", text: "未测试" });
      return;
    }
    out.textContent = "正在识别…";
    out.className = "muted";
    try {
      const res = await fetch("api/asr/test", {
        method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: toInt16(test.chunks),
      });
      const d = await res.json();
      if (!res.ok || d.ok === false) throw new Error(d.error || "识别失败");
      const text = (d.text || "").trim();
      if (text) {
        finish(`识别到（${d.seconds} 秒录音，用时 ${(d.ms / 1000).toFixed(1)} 秒）：${text}`, "good",
          { state: "ok", text: `可用，识别到 ${text.length} 个字` });
      } else {
        finish("录音里没有识别出文字。请离麦克风近一点，或在系统设置里换一个麦克风，再试一次。", "bad-text",
          { state: "warn", text: "没有识别出文字" });
      }
    } catch (err) {
      finish(`没能识别：${err.message}`, "bad-text", { state: "bad", text: "识别失败" });
    }
  }

  function renderStrip() {
    setChip("mic", check.mic.state === "unknown" ? "" : check.mic.state, check.mic.text);
  }

  /* ---------- 模式切换 ---------- */
  function setMode(mode) {
    if (mode === "replay" && live.running) { toast("先结束上课，再切换到回放。"); return; }
    if (mode === "replay" && !replay) { toast("这门课没有回放。回放只用在这门课前整理过转写的课上。"); mode = "live"; }
    setPlaying(false);
    live.mode = mode === "replay" ? "replay" : "live";
    const on = isLive();
    $("#tab-live").classList.toggle("on", on);
    $("#tab-replay").classList.toggle("on", !on);
    $("#live-controls").hidden = !on;
    $("#replay-controls").hidden = on;
    $("#strip").hidden = !on;
    $("#end-panel").hidden = true;
    $("#drawer").hidden = true;
    $("#mode-pill").textContent = on ? "实时模式" : "回放模式 · 指令为课前预写";
    $("#mode-pill").title = on ? "声音由本机程序实时识别和整理，随讲随出。"
      : "这是用已有转写做的回放，结构指令是课前离线写好的，不是实时生成。";
    try { localStorage.setItem(`lecture-mode:${course.id}`, live.mode); } catch (err) { /* 存不了就算了 */ }
    if (on) {
      // 回到上课：把这节课已经发生的内容重新摆出来
      endedShown = false;
      const happened = live.events;
      live.events = [];
      resetLive();
      handleEvents(happened, false);
      storeKey = liveStoreKey();
      renderLiveButton(); renderLiveStatus();
    } else {
      endedShown = false;
      state.applied = 0;
      storeKey = replayStoreKey;
      resetState();
      buildReplayIndex();
    }
    loadMarks(storeKey, false);
    if (!on) seek(0);
    renderMarks();
  }

  /* ---------- 事件（上课相关） ---------- */
  $("#tab-live").addEventListener("click", () => setMode("live"));
  $("#tab-replay").addEventListener("click", () => setMode("replay"));
  $("#btn-live").addEventListener("click", startLive);
  document.querySelectorAll(".schip").forEach((el) => el.addEventListener("click", () => openSetup(el.dataset.sec)));
  $("#setup-close").addEventListener("click", () => { $("#setup").hidden = true; });
  $("#setup").addEventListener("click", (e) => { if (e.target === e.currentTarget) $("#setup").hidden = true; });
  $("#setup-save").addEventListener("click", () => saveSettings(false));
  $("#brain-refresh").addEventListener("click", refreshBrain);
  $("#brain-test").addEventListener("click", testBrain);
  $("#cloud-refresh").addEventListener("click", refreshCloud);
  $("#cloud-clear").addEventListener("click", clearCloudKey);
  $("#cloud-provider").addEventListener("change", () => {
    const id = $("#cloud-provider").value;
    $("#cloud-url").value = presets[id]?.url || "";
    $("#cloud-model").value = "";
    $("#cloud-model").placeholder = `模型名，例如 ${presets[id]?.example || "…"}`;
    $("#cloud-model-list").innerHTML = "";
  });
  for (const radio of document.querySelectorAll('input[name="brain"]')) {
    radio.addEventListener("change", renderBrainPanels);
  }
  $("#mic-test").addEventListener("click", micTestStart);
  $("#mic-stop").addEventListener("click", micTestStop);

  /* ---------- 换课件 / 上传课件 ---------- */
  async function openPicker() {
    $("#picker").hidden = false;
    const list = $("#picker-list");
    list.innerHTML = "<li><button disabled><b>读取中…</b></button></li>";
    await refreshPicker();
  }

  async function refreshPicker() {
    const list = $("#picker-list");
    if (!helper) return refreshPickerWeb();
    try {
      const data = await api("GET", "api/courses");
      const items = data.courses || [];
      list.innerHTML = items.map((c) => {
        const cur = c.id === courseId ? " current" : "";
        return `<li class="${cur.trim()}"><button data-course="${esc(c.id)}"><b>${esc(c.title)}</b>` +
          `<small>${esc(c.teacher || "未填老师")} · ${c.slides} 页 · ${c.nodes} 个章节${c.has_replay ? " · 有回放" : ""}${cur ? " · 当前" : ""}</small></button></li>`;
      }).join("") || "<li><button disabled><b>还没有课程</b></button></li>";
      for (const b of list.querySelectorAll("button[data-course]")) {
        b.addEventListener("click", () => {
          if (b.dataset.course === courseId) { $("#picker").hidden = true; return; }
          location.href = `?course=${encodeURIComponent(b.dataset.course)}`;
        });
      }
    } catch (err) {
      list.innerHTML = `<li><button disabled><b>读取失败：${esc(err.message)}</b></button></li>`;
    }
  }

  async function refreshPickerWeb() {
    const list = $("#picker-list");
    const items = web.listCourses();
    list.innerHTML = items.length ? items.map((c) => {
      const cur = c.id === (webPkg ? webPkg.id : "") ? " current" : "";
      return `<li class="${cur.trim()}"><button data-course="${esc(c.id)}"><b>${esc(c.title)}</b>` +
        `<small>${esc(c.teacher || "未填老师")} · ${c.slides} 页 · ${c.nodes} 个章节${cur ? " · 当前" : ""}</small></button></li>`;
    }).join("") : "<li><button disabled><b>还没有课程包</b></button></li>";
    for (const b of list.querySelectorAll("button[data-course]")) {
      b.addEventListener("click", () => {
        if (b.dataset.course === (webPkg ? webPkg.id : "")) { $("#picker").hidden = true; return; }
        if (live.running) { toast("上课过程中不能换课件，请先结束上课。"); return; }
        location.href = `?course=${encodeURIComponent(b.dataset.course)}`;
      });
    }
  }

  async function openPackage(getter, doing = "正在读取…") {
    if (live.running) { toast("上课过程中不能换课件，请先结束上课。"); return; }
    const status = $("#pkg-status");
    const btn = $("#pkg-open");
    btn.disabled = true;
    status.textContent = doing;
    try {
      const { pkg, warnings } = await getter();
      status.textContent = `已生成「${pkg.title}」：${pkg.slide_count} 页、${pkg.glossary.length} 条术语，一秒后打开。`
        + (warnings && warnings.length ? ` 提示：${warnings.join(" ")}` : "");
      if (warnings && warnings.length) await new Promise((r) => setTimeout(r, 2500));
      await new Promise((r) => setTimeout(r, 1000));
      location.href = `?course=${encodeURIComponent(pkg.id)}`;
    } catch (err) {
      status.textContent = `没能读入：${err.message}`;
    }
    btn.disabled = false;
  }

  async function waitForEnrichment() {
    if (!helper) return;
    // 上传后大脑在后台补术语和关键词：先等到“正在补充”，等它结束再刷新一次页面。
    // 一开始就不在补充的话什么都不做，否则会反复刷新。
    let seen = false, waited = 0;
    while (waited < 100) {
      let on = false;
      try { on = (await api("GET", `api/course/status?id=${encodeURIComponent(courseId)}`)).enriching; }
      catch (err) { return; }
      if (!on) { if (seen) location.reload(); return; }
      if (!seen) toast("大脑正在后台补充术语和每页关键词，好了会自动刷新。", 8000);
      seen = true;
      await new Promise((r) => setTimeout(r, 5000));
      waited += 1;
    }
  }

  async function uploadCourse() {
    const file = $("#upload-file").files[0];
    const status = $("#upload-status");
    if (!file) { status.textContent = "请先选择一个 PDF、PPTX 或 Word 文件。"; return; }
    if (live.running) { status.textContent = "上课过程中不能换课件，请先结束上课。"; return; }
    const btn = $("#upload-btn");
    btn.disabled = true;
    status.textContent = "正在读取课件并生成大纲，通常几秒；连着大脑的话，后台还要花几分钟补术语和关键词…";
    try {
      const form = new FormData();
      form.append("file", file);
      if ($("#upload-teacher").value.trim()) form.append("teacher", $("#upload-teacher").value.trim());
      const res = await fetch("api/course/upload", { method: "POST", body: form });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) throw new Error(data.error || `上传失败（${res.status}）`);
      if (data.warnings && data.warnings.length) {
        status.textContent = `已生成。提示：${data.warnings.join(" ")}  （一秒后跳转）`;
        await new Promise((r) => setTimeout(r, 2500));
      }
      location.href = `?course=${encodeURIComponent(data.course.id)}`;
    } catch (err) {
      status.textContent = `没能生成：${err.message}`;
    }
    btn.disabled = false;
  }

  /* ---------- 启动 ---------- */
  $("#course-title").textContent = course.teacher ? `${course.title} · ${course.teacher}` : course.title;
  if (!replay) {
    $("#tab-replay").title = "这门课没有回放";
    $("#tab-replay").classList.add("disabled");
  }
  $("#btn-picker").addEventListener("click", openPicker);
  $("#picker-close").addEventListener("click", () => { $("#picker").hidden = true; });
  $("#picker").addEventListener("click", (e) => { if (e.target === e.currentTarget) $("#picker").hidden = true; });
  $("#upload-btn").addEventListener("click", uploadCourse);
  const params = new URLSearchParams(location.search);
  let startMode = "live";
  try { startMode = localStorage.getItem(`lecture-mode:${course.id}`) || "live"; } catch (err) { /* ignore */ }
  if (params.get("mode")) startMode = params.get("mode");
  if (params.get("t") !== null) startMode = "replay";
  if (params.get("view") === "mindmap") setView("mindmap");
  const webPkg = webLoaded && webLoaded.pkg;
  if (!helper) {
    web.state.settings = web.loadSettings();
    $("#radio-web").hidden = false;
    $("#sec-device").hidden = true;
    $("#sec-asr").hidden = true;
    $("#mic-stop").hidden = true;
    $("#picker-upload-helper").hidden = true;
    $("#picker-upload-web").hidden = false;
    // 网页版的声音识别不在本机：Chrome / Edge 会上传到谷歌，必须开启 VPN / 代理；Safari 用苹果的识别
    $("#sec-mic h3 .hint").textContent = "网页版的识别在浏览器里进行：用 Chrome / Edge 前请先开启 VPN（代理要开系统代理或 TUN 模式），声音会上传给谷歌识别";
    $("#asr-status").textContent = "Chrome / Edge 的识别要连谷歌，请先开启 VPN。";
    $("#picker-upload-web").querySelector("p").textContent = webPkg
      ? "换一门课：上传新的课件（PDF、PPTX、Word）直接生成，或打开另一份课程包（course_package.json）。"
      : "还没有课程包。上传一份课件（PDF、PPTX、Word），或打开课前准备好的 course_package.json。";
    $("#pkg-open").addEventListener("click", () => {
      const file = $("#pkg-file").files[0];
      if (!file) { $("#pkg-status").textContent = "请先选择一个课件或课程包文件。"; return; }
      const courseware = !/\.json$/i.test(file.name) && !/json/i.test(file.type || "");
      openPackage(() => web.addCourseFromFile(file, (done, total) => {
        $("#pkg-status").textContent = `正在读取课件，第 ${done} / ${total} 页…`;
      }), courseware ? "正在准备课件解析组件（第一次使用要下载几 MB，之后会缓存）…" : "正在读取…");
    });
    $("#pkg-fetch").addEventListener("click", () => openPackage(async () => {
      const url = $("#pkg-url").value.trim();
      if (!url) throw new Error("请先填课程包的网址");
      const loaded = await web.loadCourse(courseId, new URLSearchParams({ pkg: url }));
      return { pkg: loaded.pkg, warnings: [] };
    }));
  }
  setMode(replay && startMode === "replay" ? "replay" : "live");
  if (params.get("node")) openDrawer(params.get("node"));
  // 自测：selftest=marks 时走一遍标记流程，用来检查显示和保存
  if (params.get("selftest") === "marks") {
    addMark("key", null, lastRevealedIdx());
    addMark("confused", "svm-kernel", null);
  }
  if (isLive()) loadCheck();
  if (!helper && !webPkg) setTimeout(() => openPicker(), 300);
  resumeLive();
  waitForEnrichment();
  // 自测入口：只有地址里带 selftest 参数时才暴露，自动测试工具用它操作页面
  if (params.has("selftest")) {
    window.__lecture = { live, state, startLive, stopLive, setMode, openSetup, micTestStart, micTestStop, resumeLive, openPicker, refreshPicker };
    if (params.get("selftest") === "live") setTimeout(() => startLive(), 400);
  }
})().catch((err) => {
  document.body.innerHTML = `<div style="padding:40px;font-size:16px">页面加载失败：${String(err.message || err)}</div>`;
  console.error(err);
});
