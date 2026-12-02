"""两个语言版本的“实时整理逻辑”是否一致：用真实的 29 批课堂转写，Python 版照常跑一遍并记下每批的材料、
模型的回答和处理结果；再让 JavaScript 版（web/core/live-core.js）喂同样的句子、回答同样的回答，逐批比对：
给大脑的材料、应用指令后的事件、最终的大纲节点、当前节点和关系链。

用法：.venv/bin/python tools/js_live_parity.py [模型名，默认 qwen3.5:2b]
需要 Ollama 在跑（用 2B 生成回答，只是为了得到真实的回答内容，本身快慢、对错都不重要）。
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.brain import OllamaBrain  # noqa: E402
from app.course import load_course  # noqa: E402
from app.live import MIN_CHARS_FOR_BRAIN, LiveSession  # noqa: E402
from app.settings import DEFAULTS  # noqa: E402
from tools.eval_brain import sentences_from_replay  # noqa: E402

DATA = ROOT / "data" / "cds701-lec3"
OLLAMA = "http://localhost:11434"
MODEL = sys.argv[1] if len(sys.argv) > 1 else "qwen3.5:2b"

JS = """
import { readFileSync } from "node:fs";
import { LiveOrganizer } from "@ROOT@/web/core/live-core.js";
import { ChatBrain } from "@ROOT@/web/core/brain.js";
import { makeCourse } from "@ROOT@/web/core/course.js";
const d = JSON.parse(readFileSync("@FILE@", "utf8"));
let queue = [];
class Echo extends ChatBrain { async _chat() { const r = queue.shift(); return [r, {}]; } }
const org = new LiveOrganizer(makeCourse(d.package), new Echo());
let bad = 0, shown = 0;
const fail = (what, a, b) => { bad++; if (shown++ < 3) console.log("不一致：" + what + "\\n  py: " + JSON.stringify(a).slice(0, 900) + "\\n  js: " + JSON.stringify(b).slice(0, 900)); };
let bi = 0;
async function one(batch) {
  const want = d.batches[bi++];
  const ctx = org.context(batch);
  if (JSON.stringify(ctx) !== JSON.stringify(want.ctx)) fail("材料（第 " + bi + " 批，句 " + want.idxs.join(",") + "）", want.ctx, ctx);
  queue = [...want.replies];
  const before = org.events.length;
  await org.run(batch);
  const rec = org.events.slice(before).find((e) => e.type === "instruction") || null;
  const got = rec && Object.fromEntries(Object.entries(rec).filter(([k]) => !["t", "brain_ms"].includes(k)));
  if (JSON.stringify(got ?? null) !== JSON.stringify(want.record)) fail("应用指令的结果（第 " + bi + " 批）", want.record, got ?? null);
}
for (const row of d.rows) {
  org.pushUtterance([{ text: row.raw, start: 0, end: 1 }], 0, 1, 0);
  let batch;
  while ((batch = org.readyBatch())) await one(batch);
}
if (org.pending.length) await one(org.takeBatch());   // 结尾不够一批的那几句，Python 版也会整理一次
const nodes = [...org.nodes].map(([id, n]) => [id, n]);
if (JSON.stringify(nodes) !== JSON.stringify(d.final.nodes)) fail("最终节点", [d.final.nodes.length, d.final.nodes.slice(0, 2)], [nodes.length, nodes.slice(0, 2)]);
if (org.current !== d.final.current || JSON.stringify(org.relations) !== JSON.stringify(d.final.relations)) fail("当前节点与关系链", [d.final.current, d.final.relations], [org.current, org.relations]);
console.log(bad ? `不一致 ${bad} 处` : `JS：${bi} 批全部一致，${nodes.length} 个节点，${org.relations.length} 条关系链`);
process.exit(bad ? 1 : 0);
"""


def plain(o):
    """两边写浮点数的写法不同（4. 对 4.0），整数值的浮点数统一成整数再比。"""
    return json.loads(json.dumps(o, ensure_ascii=False), parse_float=lambda s: int(float(s)) if float(s).is_integer() else float(s))


class Recorder(OllamaBrain):
    """本地 Ollama 大脑，顺便把模型每次的回答原文记下来。"""

    def __init__(self):
        super().__init__(OLLAMA, MODEL)
        self.replies = []

    def _chat(self, messages, num_predict=600):
        raw, timing = super()._chat(messages, num_predict)
        self.replies.append(raw)
        return raw, timing


def main() -> None:
    course = load_course(DATA.parent, "cds701-lec3")
    rows = sentences_from_replay()
    batches, current, chars = [], [], 0
    for row in rows:
        current.append(row)
        chars += len(row.raw)
        if chars >= MIN_CHARS_FOR_BRAIN:
            batches.append(current)
            current, chars = [], 0
    if current:
        batches.append(current)

    with tempfile.TemporaryDirectory() as d:
        session = LiveSession("parity", course, {"asr": {"engine": "cloud", "model": "small", "device": "cpu"},
                                                 "brain": DEFAULTS["brain"] | {"engine": "none"}, "language": "zh"}, Path(d))
        session.running = False
        for thread in session.threads[1:]:
            thread.join(timeout=5)
        brain = Recorder()
        out = []
        for batch in batches:
            ctx = session._context(batch)
            ctx["known_nodes"] = list(ctx["known_nodes"])
            ctx["titles"] = {k: list(v) for k, v in ctx["titles"].items()}
            brain.replies = []
            entry, stats = brain.think(ctx)
            record = None
            if entry is not None:
                session._apply(entry, batch, 100, stats)
                record = {k: v for k, v in session.events[-1].items() if k not in ("t", "brain_ms")}
            out.append(plain({"idxs": [s.idx for s in batch], "ctx": ctx, "replies": list(brain.replies), "record": record}))
        final = plain({"nodes": [[nid, dict(n)] for nid, n in session.nodes.items()],
                       "current": session.current, "relations": session.relations})
        session.stop()

    payload = {"package": json.loads((DATA / "course_package.json").read_text(encoding="utf-8")),
               "rows": [{"raw": r.raw, "text": r.text} for r in rows], "batches": out, "final": final}
    path = Path(tempfile.gettempdir()) / "live-parity.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    ok = sum(1 for b in out if b["record"])
    print(f"Python：{len(batches)} 批，整理成功 {ok}，{len(final['nodes'])} 个节点，{len(final['relations'])} 条关系链")
    js = subprocess.run(["node", "--input-type=module", "-e",
                        JS.replace("@ROOT@", ROOT.as_uri()).replace("@FILE@", json.dumps(str(path))[1:-1])], capture_output=True, text=True)
    print(js.stdout.strip()[:5000], js.stderr.strip()[:1500])
    raise SystemExit(js.returncode)


if __name__ == "__main__":
    main()
