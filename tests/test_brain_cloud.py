"""云端大脑（OpenAI 兼容接口）：连通检查、密钥错误提示、JSON 模式不被支持时自动退回。用本机假服务模拟服务商。"""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.brain import CloudBrain, parse_json_object, SYSTEM_PROMPT  # noqa: E402

GOOD = {"s": [1, 1], "chapter": "概述", "at": "sec-intro", "point": "测试", "add": [], "terms": [], "relations": []}
SEEN: list[dict] = []


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get("Authorization") != "Bearer sk-good":
            return self._send(401, {"error": {"message": "Invalid API key"}})
        self._send(200, {"data": [{"id": "m-small"}, {"id": "m-big"}]})

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        SEEN.append(payload)
        if self.headers.get("Authorization") != "Bearer sk-good":
            return self._send(401, {"error": {"message": "Invalid API key"}})
        if "response_format" in payload:
            return self._send(400, {"error": {"message": "response_format is not supported"}})
        content = "```json\n" + json.dumps(GOOD, ensure_ascii=False) + "\n```"
        self._send(200, {"choices": [{"message": {"content": content}}], "usage": {"prompt_tokens": 120, "completion_tokens": 30}})


def main():
    srv = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}/v1"
    try:
        b = CloudBrain(base, "sk-good", "m-big")
        ok, msg = b.ping()
        assert ok and "m-big" in msg, (ok, msg)
        b2 = CloudBrain(base, "sk-good", "m-none")
        ok, msg = b2.ping()
        assert not ok and "m-small" in msg, (ok, msg)
        b3 = CloudBrain(base, "sk-bad", "m-big")
        ok, msg = b3.ping()
        assert not ok and "401" in msg and "密钥" in msg, (ok, msg)
        ok, msg = CloudBrain(base, "", "m-big").ping()
        assert not ok and "密钥" in msg, (ok, msg)
        assert CloudBrain(base, "sk-good", "").models() == ["m-big", "m-small"]

        assert b.json_mode is True
        entry, stats = b.think({"known_nodes": {"sec-intro"}, "known_terms": set(), "new_sentences": [{"n": 1, "text": "你好"}]})
        assert entry == GOOD and stats["attempts"] == 1, (entry, stats)
        assert b.json_mode is False, "服务商不认 response_format 后应该记住，下次不再带"
        assert SEEN[-1]["messages"][0]["content"] == SYSTEM_PROMPT and "response_format" not in SEEN[-1]
        assert "known_nodes" not in SEEN[-1]["messages"][1]["content"]

        assert parse_json_object('{"a": 1}') == {"a": 1}
        assert parse_json_object('好的，这是结果：\n```json\n{"a": 2}\n```') == {"a": 2}
        try:
            parse_json_object("没有 JSON")
            raise AssertionError("应该报错")
        except ValueError:
            pass
    finally:
        srv.shutdown()
    print("cloud brain tests passed")


if __name__ == "__main__":
    main()


def test_repair():
    from app.brain import repair_instruction, validate_instruction
    known = {"sec-a", "aside", "old"}
    terms = {"knn", "svm"}
    titles = {"sec-a": (None, "A 节"), "old": ("sec-a", "模型状态")}
    e = {"s": [3, 3], "at": "new-1", "point": "一句话",
         "add": [{"id": "new-1", "parent": "sec-a", "title": "模型状态"},      # 已有同名节点：重复，去掉
                 {"id": "x", "parent": "nope", "title": "父节点不存在"},         # 去掉
                 {"id": "y", "parent": "x", "title": "挂在被去掉的节点下"},     # 改挂到 x 的父节点（nope 不存在，所以也去掉）
                 {"id": "sec-a", "parent": "aside", "title": "换 id"},          # id 重复但不是重复节点：改名
                 {"parent": "aside", "title": "没有 id"},                        # 没有 id：补一个
                 "bad"],
         "terms": ["knn", "经验", "svm", "probability model"], "relations": [{"kind": "cause", "text": "A → B"}, {"kind": "weird", "text": "x"}]}
    r = repair_instruction(e, known, terms, titles)
    assert [{k: v for k, v in n.items() if k != "explain"} for n in r["add"]] == [
        {"id": "sec-a-2", "parent": "aside", "title": "换 id"}, {"id": "pt-5", "parent": "aside", "title": "没有 id"}], r["add"]
    assert r["at"] == "old", "高亮的是重复的新增节点，应改成已有的那个节点"
    assert r["terms"] == ["knn", "svm"] and r["relations"] == [{"kind": "cause", "text": "A → B"}], (r["terms"], r["relations"])
    assert validate_instruction(r, known, terms) == []

    # 没有句子范围 s 也合格：实时模式的范围由程序决定
    assert validate_instruction({"at": "sec-a", "point": "x", "add": [], "terms": [], "relations": []}, known, terms) == []
    # 高亮节点不存在：修不了，必须报错
    e2 = repair_instruction({"at": "ghost", "point": "x", "add": []}, known, terms, titles)
    assert any("高亮的节点不存在" in x for x in validate_instruction(e2, known, terms))
    # 没有讲解点：修不了
    assert any("缺少当前讲解点" in x for x in validate_instruction(repair_instruction({"at": "sec-a", "add": []}, known, terms), known, terms))
    # 挂在本次前面新增节点下的节点保留
    r3 = repair_instruction({"at": "p1", "point": "x", "add": [
        {"id": "p1", "parent": "sec-a", "title": "父"}, {"id": "c1", "parent": "p1", "title": "子"}]}, known, terms, titles)
    assert [n["id"] for n in r3["add"]] == ["p1", "c1"] and r3["at"] == "p1", r3
    # 被去掉的节点（父节点不存在）后面被引用：改成它已知的父节点
    r4 = repair_instruction({"at": "z", "point": "x", "add": [
        {"id": "z", "parent": "nope", "title": "没有父节点"}, {"id": "w", "parent": "z", "title": "子"}]}, known, terms, titles)
    assert r4["add"] == [] and r4["at"] == "z", r4
    # 同一条指令里两个新增节点标题相同：留第一个，高亮第二个时应改成第一个的 id（字符串），而不是别的
    r5 = repair_instruction({"at": "n2", "point": "x", "add": [
        {"id": "n1", "parent": "sec-a", "title": "新要点"}, {"id": "n2", "parent": "sec-a", "title": "新要点"}]}, known, terms, titles)
    assert [n["id"] for n in r5["add"]] == ["n1"] and r5["at"] == "n1", r5
    assert validate_instruction(r5, known, terms) == []


def test_no_json():
    """回答里没有合法 JSON（比如输出太长被截断）：不能崩，要让它重做一次；两次都不行才算失败。"""
    from app.brain import ChatBrain

    class Echo(ChatBrain):
        def __init__(self, replies):
            self.replies = list(replies)
            self.turns = []

        def _chat(self, messages, num_predict=600):
            self.turns.append([m["content"] for m in messages])
            return self.replies.pop(0), {}

    ctx = {"known_nodes": {"sec-a"}, "known_terms": set(), "new_sentences": [{"n": 1, "text": "你好"}]}
    good = json.dumps({"at": "sec-a", "point": "x", "add": [], "terms": [], "relations": []})
    b = Echo(["让我想想：{\"at\": \"sec-a\", \"poi", good])
    entry, stats = b.think(ctx)
    assert entry and entry["at"] == "sec-a" and stats["attempts"] == 2, (entry, stats)
    assert len(b.turns) == 2 and b.turns[1][-2].startswith("让我想想") and b.turns[1][-1].startswith("上面的输出里没有合法的 JSON"), b.turns[1]
    b2 = Echo(["没有 JSON", "还是没有"])
    entry, stats = b2.think(ctx)
    assert entry is None and stats["attempts"] == 2 and "不是合法 JSON" in stats["error"], (entry, stats)
    print("no-json retry tests passed")
