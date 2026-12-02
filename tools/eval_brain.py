"""大脑离线评估：把已经识别好的句子直接喂给大脑，看它整理得怎么样。不用等音频播放。

用法（先启动服务不需要；直接跑）：
    .venv/bin/python tools/eval_brain.py tts     # 用最近一次实时测试识别出的句子
    .venv/bin/python tools/eval_brain.py real    # 用真实课堂转写的前 132 句，和课前手写的结构对照

“real”模式下有一份参照：第 1 步课前手写的回放脚本。它不是标准答案，但方向是人核对过的，
所以用来衡量大脑有没有把话归到对的章节、有没有记下值得记的内容。
"""
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.brain import make_brain  # noqa: E402
from app.course import load_course  # noqa: E402
from app.live import MIN_CHARS_FOR_BRAIN, LiveSentence, LiveSession  # noqa: E402
from app.replay import load_replay  # noqa: E402
from app.settings import DEFAULTS  # noqa: E402

DATA = ROOT / "data" / "cds701-lec3"
SETTINGS = {"asr": {"engine": "cloud", "model": "small", "device": "cpu"},
            "brain": DEFAULTS["brain"] | {"model": os.environ.get("EVAL_MODEL", "qwen3.5-9b:q5km")}, "language": "zh"}
# 每段的结论另存一份，方便几个模型之间对比：EVAL_OUT=某个.json
OUT = os.environ.get("EVAL_OUT")
# EVAL_CLOUD=1：改用设置页里保存的云端大脑（地址、密钥、模型都从 data/settings.json 读，不在命令行里出现密钥）
if os.environ.get("EVAL_CLOUD"):
    _saved = json.loads((ROOT / "data" / "settings.json").read_text(encoding="utf-8")).get("brain", {})
    if _saved.get("engine") != "cloud" or not all(_saved.get(k) for k in ("url", "model", "key")):
        sys.exit("EVAL_CLOUD 需要先在设置页选“云端大模型”并填好地址、密钥和模型")
    SETTINGS["brain"] = dict(_saved)


def chapter_of(nid: str, parents: dict) -> str | None:
    """节点所属的一级章节：沿 parent 往上走到头。"""
    seen = []
    while nid and nid not in seen:
        seen.append(nid)
        nid = parents.get(nid)
    return seen[-1] if seen else None


def sentences_from_session() -> list[LiveSentence]:
    # 取句子最多的那一次（浏览器测试会留下只有几句的短记录）
    runs = []
    for run in sorted((DATA / "sessions").glob("live-*")):
        lines = [line for line in (run / "transcript.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        if lines:
            runs.append((len(lines), run, lines))
    if not runs:
        sys.exit("还没有实时测试的记录")
    count, run, lines = max(runs, key=lambda x: x[0])
    rows = [json.loads(line) for line in lines]
    print(f"用句子最多的一次实时测试转写：{run.name}，{count} 句")
    return [LiveSentence(r["idx"], r["t_start"], r["t_end"], r["raw"], [{"t": r["text"], "fix": None}],
                         r["changes"], r["text"]) for r in rows]


def sentences_from_replay() -> list[LiveSentence]:
    segs = load_replay(DATA.parent, "cds701-lec3")["segments"]
    rows = [r for seg in segs for r in seg["rows"]]
    print(f"用真实转写的前 {len(rows)} 句")
    return [LiveSentence(r["idx"], 0.0, 1.0, r["raw"], r["parts"], [], "".join(p["t"] for p in r["parts"])) for r in rows]


def all_parents(extra_parents: dict) -> dict:
    parents = {nid: n.get("parent") for nid, n in load_course(DATA.parent, "cds701-lec3").nodes.items()}
    parents.update(extra_parents)
    return parents


def chapter_name(entry: dict, title: dict, parents: dict) -> str:
    """模型写的章节名；精简提示下模型不写 chapter，就从它高亮的节点往上找一级章节的标题。"""
    if entry.get("chapter"):
        return entry["chapter"]
    top = chapter_of(entry.get("at", ""), parents)
    return f"（按高亮节点推算）{title.get(top, top)}"


def relation_to_reference(at: str, hand_ats: list[str], title: dict, extra_parents: dict) -> str:
    """大脑高亮的节点和手写参照的关系：same / around（互为上下级）/ diff。"""
    if at in hand_ats:
        return "same"
    parents = all_parents(extra_parents)

    def chain(nid: str) -> set[str]:
        out = set()
        while nid and nid not in out:
            out.add(nid)
            nid = parents.get(nid)
        return out
    for hand in hand_ats:
        if at in chain(hand) or (hand in chain(at)):  # 大脑选的是参照节点的上级，或参照节点是大脑所选的上级
            return "around"
    return "diff"


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "tts"
    course = load_course(DATA.parent, "cds701-lec3")
    rows = sentences_from_session() if mode == "tts" else sentences_from_replay()
    reference = None
    extra_parents: dict = {}
    if mode == "real":
        replay = load_replay(DATA.parent, "cds701-lec3")
        reference = replay["segments"]
        extra_parents = {n["id"]: n["parent"] for n in replay["extra_nodes"]}

    import tempfile
    with tempfile.TemporaryDirectory() as d:
        session = LiveSession("eval", course, SETTINGS, Path(d))
        session.running = False  # 不启动它自己的识别和大脑线程，下面手动驱动
        for thread in session.threads[1:]:
            thread.join(timeout=5)
        if os.environ.get("EVAL_COMPACT"):
            # 和浏览器里的小模型用同一份精简提示与材料，这样比的是模型本身，不是提示的差别
            from app.brain import COMPACT_SYSTEM_PROMPT
            from app.live import compact_context
            session.brain.system_prompt = COMPACT_SYSTEM_PROMPT
            full_context = session._context
            session._context = lambda batch: compact_context(full_context(batch))
            print("用精简提示和材料（EVAL_COMPACT）")

        title = {nid: n["title"] for nid, n in course.nodes.items()}
        batches, current, chars = [], [], 0
        for row in rows:
            current.append(row)
            chars += len(row.raw)
            if chars >= MIN_CHARS_FOR_BRAIN:
                batches.append(current)
                current, chars = [], 0
        if current:
            batches.append(current)

        results, total_ms, retries, failures = [], 0, 0, 0
        for batch in batches:
            ctx = session._context(batch)
            t0 = time.time()
            entry, stats = session.brain.think(ctx)
            used = round((time.time() - t0) * 1000)
            total_ms += used
            span = f"句 {batch[0].idx}–{batch[-1].idx}"
            if entry is None:
                failures += 1
                print(f"\n{span}  失败（{used / 1000:.1f} 秒）：{stats.get('error', '')[:120]}")
                print(f"  读题 {stats.get('read_tokens', 0)}/{stats.get('read_ms', 0) / 1000:.1f} 秒，作答 {stats.get('write_tokens', 0)}/{stats.get('write_ms', 0) / 1000:.1f} 秒")
                continue
            retries += stats.get("attempts", 1) > 1
            before = set(session.nodes)
            session._apply(entry, batch, used, stats)
            added = [n for n in session.nodes if n not in before]
            at = entry["at"]
            print(f"\n{span}  {used / 1000:.1f} 秒" + (f"（第一次不合格：{stats.get('error', '')[:150]}）" if stats.get("attempts", 1) > 1 else "")
                  + f"  [读题 {stats.get('read_tokens', 0)} 字符段/{stats.get('read_ms', 0) / 1000:.1f} 秒，"
                    f"作答 {stats.get('write_tokens', 0)} 字符段/{stats.get('write_ms', 0) / 1000:.1f} 秒]")
            print(f"  大脑认为属于：{chapter_name(entry, title, all_parents(extra_parents))}  →  高亮「{title.get(at, at)}」")
            for nid in added:
                n = session.nodes[nid]
                print(f"  新增：「{n['title']}」 挂在「{title.get(n['parent'], n['parent'])}」下")
            if entry.get("relations"):
                print(f"  关系链：{'; '.join(r['text'] for r in entry['relations'])}")
            print(f"  讲解点：{entry['point']}")
            if entry.get("terms"):
                print(f"  术语：{'; '.join(entry['terms'])}")
            verdict = ""
            if reference:
                # 参照：第 1 步课前手写的回放脚本。它不是标准答案，但方向是人核对过的。
                # 高亮同一节点，或一个是另一个的上下级（手写版常高亮挂在某一节下面的新增节点），都算位置对。
                hand = [seg["instruction"] for seg in reference if seg["s"][0] <= batch[-1].idx and seg["s"][1] >= batch[0].idx]
                hand_ats = [i["at"] for i in hand]
                hand_adds = sum(len(i["add"]) for i in hand)
                relation = relation_to_reference(at, hand_ats, title, extra_parents)
                names = "」「".join(title.get(a, a) for a in dict.fromkeys(hand_ats))
                label = {"same": "一致", "around": "位置对（上下级）", "diff": "不一致"}[relation]
                print(f"  手写参照：高亮「{names}」，新增 {hand_adds} 个 → {label}")
                verdict = relation
                parents = all_parents(extra_parents)
                chapter_ok = any(chapter_of(at, parents) == chapter_of(h, parents) for h in hand_ats)
            results.append({"span": span, "at": at, "title": title.get(at, at), "added": [session.nodes[n]["title"] for n in added],
                            "chapter_ok": chapter_ok if reference else None,
                            "ms": used, "verdict": verdict, "point": entry["point"], "hand": list(dict.fromkeys(hand_ats)) if reference else [],
                            "tokens": (stats.get("read_tokens", 0), stats.get("write_tokens", 0))})

        print("\n========== 汇总 ==========")
        brain = session.brain
        print(f"大脑：{type(brain).__name__}" + (f"（{brain.model}）" if getattr(brain, "model", "") else ""))
        print(f"大脑调用 {len(batches)} 次：成功 {len(results)}，失败 {failures}，重试后成功 {retries}")
        if results:
            ms = [r["ms"] for r in results]
            read = sum(r["tokens"][0] for r in results)
            write = sum(r["tokens"][1] for r in results)
            print(f"每次耗时：平均 {sum(ms) / len(ms) / 1000:.1f} 秒，最慢 {max(ms) / 1000:.1f} 秒")
            print(f"高亮了 {len({r['at'] for r in results})} 个不同节点；新增节点共 {sum(len(r['added']) for r in results)} 个")
            if read:
                print(f"用量：读 {read} + 写 {write} tokens，平均每次读 {read // len(results)}、写 {write // len(results)}")
        if reference and results:
            same = sum(1 for r in results if r["verdict"] == "same")
            around = sum(1 for r in results if r["verdict"] == "around")
            chap = sum(1 for r in results if r["chapter_ok"])
            print(f"一级章节归对：{chap}/{len(results)}")
            print(f"和手写参照对照：一致 {same}，位置对但粗细不同 {around}，归错 {len(results) - same - around}（共 {len(results)} 段）")
        if OUT:
            Path(OUT).write_text(json.dumps({"model": SETTINGS["brain"]["model"], "engine": SETTINGS["brain"]["engine"],
                                             "results": results, "failures": failures}, ensure_ascii=False, indent=1), encoding="utf-8")
        session.stop()


if __name__ == "__main__":
    main()
