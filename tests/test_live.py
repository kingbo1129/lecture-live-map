"""实时会话的单元测试：术语纠正、课堂插话节点、指令套用。不加载识别模型，不调用大脑。

用法：.venv/bin/python tests/test_live.py
"""
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.brain import ASIDE_ID, SYSTEM_PROMPT, normalize, validate_instruction  # noqa: E402
from app.course import load_course  # noqa: E402
from app.live import LiveSentence, LiveSession  # noqa: E402
from app.replay import load_replay  # noqa: E402
from app.term_corrector import TermCorrector  # noqa: E402

course = load_course(ROOT / "data", "cds701-lec3")

# 1) 实时用的纠正器和回放用的是同一套规则：真实转写上的结果必须一致
replay = load_replay(ROOT / "data", "cds701-lec3")["segments"]
live_rules = TermCorrector(list(course.terms.values()), risk_levels=("safe",))
same = total = 0
for seg in replay:
    for row in seg["rows"]:
        text, changes = live_rules.correct(row["raw"])
        total += 1
        same += text == "".join(p["t"] for p in row["parts"]) and len(changes) == sum(1 for p in row["parts"] if p["fix"])
assert total > 100 and same == total, f"{total - same} 句的纠正结果和回放不一致"
fixed = sum(1 for seg in replay for row in seg["rows"] if any(p["fix"] for p in row["parts"]))
print(f"术语纠正：{total} 句里 {same} 句与回放一致，其中 {fixed} 句有自动纠正")

# 2) 大脑用 aside 时：校验能通过，套用时容器节点自动建出来
entry = {"s": [0, 1], "at": "schedule", "point": "课程安排说明。",
         "add": [{"id": "schedule", "parent": "aside", "title": "安排：作业下周交"}], "terms": [], "relations": []}
settings = {"asr": {"engine": "cloud", "model": "small", "device": "cpu"},
            "brain": {"engine": "none", "url": "", "model": ""}, "language": "zh"}
with tempfile.TemporaryDirectory() as d:
    session = LiveSession("unit-test", course, settings, Path(d))
    assert session.nodes[ASIDE_ID]["title"] == "课堂插话", "课程包自带的“课堂插话”容器要在"
    del session.nodes[ASIDE_ID]  # 模拟一份没有这个容器的课程包
    known = set(session.nodes)
    assert "父节点不存在" in "；".join(validate_instruction(entry, known, set(course.terms))), "没有 aside 时应报父节点不存在"
    ctx = session._context([])
    assert not validate_instruction(entry, set(ctx["known_nodes"]), set(ctx["known_terms"])), "实时上下文里 aside 应该可用"
    assert "aside" in SYSTEM_PROMPT and "课堂插话" in SYSTEM_PROMPT, "给大脑的规则里要说明 aside 的用法"
    batch = [LiveSentence(0, 0.0, 2.0, "说一下安排。", [{"t": "说一下安排。", "fix": None}], [], "说一下安排。")]
    session._apply(entry, batch, 12, {"attempts": 1})
    assert session.nodes[ASIDE_ID]["title"] == "课堂插话" and session.nodes[ASIDE_ID]["parent"] is None
    # 推断出来的页不告诉大脑；按内容匹配到的才告诉
    session.prev_page, session.slide_source = 3, "inferred"
    assert session._context(batch)["slide"] is None, "推断的课件页不该喂给大脑"
    session.slide_source = "content"
    assert session._context(batch)["slide"]["page"] == 3, "内容匹配到的页应该告诉大脑"
    applied = session.events[-1]["instruction"]["add"]
    assert applied[0]["id"] == ASIDE_ID and applied[1]["id"] == "schedule", applied
    assert session.nodes["schedule"]["parent"] == ASIDE_ID and session.nodes["schedule"]["status"] == "current"
    assert session.nodes[ASIDE_ID]["status"] == "new"
    assert session.events[-1]["type"] == "instruction" and session.current == "schedule"
    session.stop()
    summary = json.loads((Path(d) / "summary.json").read_text(encoding="utf-8"))
    assert summary["running"] is False and summary["brain_ok"] == 1, summary

# 2b) 一次新增多个节点时只留一个；高亮落在被丢掉的节点上时，改为高亮它的父节点
greedy = {"s": [2, 3], "at": "second", "point": "讲了两个例子。",
          "add": [{"id": "first", "parent": "flow-cases", "title": "例子一"},
                  {"id": "second", "parent": "flow-cases", "title": "例子二"},
                  {"id": "third", "parent": "second", "title": "例子三"}], "terms": [], "relations": []}
with tempfile.TemporaryDirectory() as d:
    session = LiveSession("unit-test-2", course, settings, Path(d))
    session.running = False
    session._apply(greedy, batch, 9, {"attempts": 1})
    sent = session.events[-1]["instruction"]
    assert [n["id"] for n in sent["add"]] == ["first"] and "second" not in session.nodes, sent
    assert sent["at"] == "flow-cases" and session.current == "flow-cases", sent
    session.stop()

# 3) normalize 丢掉不合格的字段，页面拿到的结构是稳定的
clean = normalize({"at": "x", "point": "p", "add": [{"id": "a", "parent": "x", "title": "t"}, "junk"],
                   "terms": None, "relations": [{"kind": "cause", "text": "A → B"}, "junk"]})
assert clean == {"at": "x", "point": "p", "add": [{"id": "a", "parent": "x", "title": "t", "explain": ""}],
                 "terms": [], "relations": [{"kind": "cause", "text": "A → B"}]}, clean
print("实时会话测试通过")
