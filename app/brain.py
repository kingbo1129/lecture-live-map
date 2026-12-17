"""大脑：各种接法的共用格式、校验，本地 Ollama 接法和云端大模型接口（OpenAI 兼容）。

大脑每次只返回一段“改动指令”，不重画整张图。指令格式见 brain_schema()。
无论大脑是 agent、云端接口还是本地模型，输出的都必须符合这个格式；
不合格的指令会被 validate_instruction 拒绝，由调用方重试或丢弃，页面不会乱。
"""
import json
import time
import urllib.error
import urllib.request

RELATION_KINDS = ("cause", "contrast", "step")
MAX_POINT_LEN = 240
ASIDE_ID = "aside"
UNCLEAR_ID = "unclear"   # 大脑用它表示“这段话听不出讲的是什么”，程序据此不改动当前位置

SYSTEM_PROMPT = """你是一堂课上的实时笔记助手，帮助听课的人快速跟上老师的思路。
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
{"s": [13, 13], "chapter": "课堂插话", "at": "schedule-midterm", "point": "课程安排：这部分内容放到期中之后讲。", "add": [{"id": "schedule-midterm", "parent": "aside", "title": "安排：这个内容放到期中之后讲"}], "terms": [], "relations": []}"""


# 给上下文只有 4096 tokens 的小模型用的精简版：规则保留，示例只留一个；
# s 和 chapter 不用模型写（s 由程序按批次确定，chapter 由程序从 at 的标题算出来）。
COMPACT_SYSTEM_PROMPT = """你是课堂上的实时笔记助手，帮助听课的人跟上老师的思路。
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
{"at": "sec-nn", "point": "用“多层筛子”类比神经网络：逐层提取特征，最后做判断。", "add": [{"id": "nn-sieve", "parent": "sec-nn", "title": "类比：神经网络像多层筛子"}], "terms": [], "relations": []}"""


def brain_schema() -> dict:
    return {
        "s": "[第一句编号, 最后一句编号]",
        "at": "要高亮的节点 id",
        "point": "当前讲解点，一两句话",
        "add": [{"id": "新节点 id", "parent": "父节点 id", "title": "小标题", "explain": "可选"}],
        "terms": ["术语 id"],
        "relations": [{"kind": "cause | contrast | step", "text": "A → B"}],
    }


def _check_common(entry: dict, known_nodes: set[str], known_terms: set[str],
                  local: set[str], tag: str) -> list[str]:
    errors: list[str] = []
    adds = entry.get("add") or []
    if not isinstance(adds, list):
        return [f"{tag}: add 应为列表"]
    for n in adds:
        if not isinstance(n, dict):
            errors.append(f"{tag}: add 里有一项不是对象")
            continue
        nid = n.get("id")
        if not isinstance(nid, str) or not nid.strip():
            errors.append(f"{tag}: 新增节点缺少 id")
            continue
        if nid in known_nodes or nid in local:
            errors.append(f"{tag}: 节点 id 重复：{nid}")
        local.add(nid)
        parent = n.get("parent")
        # 模型偶尔会把 id 写成对象或数字：那不是合法 id，按“不存在”报错，而不是崩掉
        if not isinstance(parent, str) or (parent not in known_nodes and parent not in local):
            errors.append(f"{tag}: 节点 {nid} 的父节点不存在：{parent}")
        if not str(n.get("title", "")).strip():
            errors.append(f"{tag}: 节点 {nid} 没有标题")

    at = entry.get("at")
    if not isinstance(at, str) or (at not in known_nodes and at not in local and at != UNCLEAR_ID):
        errors.append(f"{tag}: 高亮的节点不存在：{at}")

    terms = entry.get("terms") or []
    if not isinstance(terms, list):
        errors.append(f"{tag}: terms 应为列表")
    else:
        for tid in terms:
            if not isinstance(tid, str) or tid not in known_terms:
                errors.append(f"{tag}: 术语不存在：{tid}")

    rels = entry.get("relations") or []
    if not isinstance(rels, list):
        errors.append(f"{tag}: relations 应为列表")
    else:
        for r in rels:
            if not isinstance(r, dict) or r.get("kind") not in RELATION_KINDS or not r.get("text"):
                errors.append(f"{tag}: 关系链格式不对：{r}")

    point = entry.get("point")
    if at != UNCLEAR_ID and (not isinstance(point, str) or not point.strip()):
        errors.append(f"{tag}: 缺少当前讲解点")
    elif len(point) > MAX_POINT_LEN:
        errors.append(f"{tag}: 当前讲解点超过 {MAX_POINT_LEN} 字")
    return errors


MAX_TERMS = 6


def validate_instruction(entry: dict, known_nodes: set[str], known_terms: set[str]) -> list[str]:
    """检查实时模式下大脑返回的一条指令。空列表表示合格。

    这里不检查 s（句子范围）：实时模式下范围由程序按批次确定，模型写什么都不会被用到。
    """
    if not isinstance(entry, dict):
        return ["指令不是 JSON 对象"]
    return _check_common(entry, known_nodes, known_terms, set(), "指令")


def repair_instruction(entry: dict, known_nodes: set[str], known_terms: set[str],
                       titles: dict[str, tuple[str, str]] | None = None) -> dict:
    """把小模型常犯的、不影响意思的错误就地修好，而不是整段丢掉。

    - 术语、关系链里不认识的条目：直接去掉。
    - 新增节点的父节点不存在、没有标题：去掉这个节点；后面引用它的地方改成它的父节点。
    - 同一父节点下已有同名节点：当作重复、去掉，引用它的地方改成那个已有节点。
    - 新增节点 id 和已有的重复（但不是同名节点）：换个不重复的 id。
    高亮节点和当前讲解点修不了（不知道该换成什么），留给校验去报错、让模型重做。
    titles：{节点 id: (父节点 id, 标题)}，用来判断新增节点是不是已有的节点；不给就只按 id 判断。
    """
    titles = titles or {}
    out = dict(entry)
    out["terms"] = [t for t in _list(entry.get("terms")) if isinstance(t, str) and t in known_terms][:MAX_TERMS]
    out["relations"] = [{"kind": r["kind"], "text": str(r["text"]).strip()}
                        for r in _list(entry.get("relations"))
                        if isinstance(r, dict) and r.get("kind") in RELATION_KINDS and str(r.get("text", "")).strip()][:1]
    kept: list[dict] = []
    final_ids: set[str] = set()
    alias: dict[str, str] = {}  # 原 id → 现在指的节点 id（被去掉的节点指向它的父节点）
    for n in _list(entry.get("add")):
        if not isinstance(n, dict):
            continue
        title = str(n.get("title", "")).strip()
        raw_parent = n.get("parent")
        parent = alias.get(raw_parent, raw_parent) if isinstance(raw_parent, str) else raw_parent  # 不是字符串的父节点没法查别名
        orig = n.get("id") if isinstance(n.get("id"), str) else ""
        if not title or (parent not in known_nodes and parent not in final_ids):
            if orig and parent in known_nodes:
                alias[orig] = parent
            continue
        if not orig.strip():
            orig = "pt-" + str(len(known_nodes) + len(kept) + 1)
        taken = known_nodes | final_ids | set(alias.values())
        same_known = [k for k, (par, t) in titles.items() if k in known_nodes and par == parent and t.strip() == title]
        same_new = [k["id"] for k in kept if k["parent"] == parent and k["title"] == title]
        if same_known or same_new:
            # 同一父节点下已经有同名节点：这是重复，不再新增；引用它的地方指向那个已有节点
            alias[n.get("id") if isinstance(n.get("id"), str) else ""] = (same_known or same_new)[0]
            continue
        if orig in taken:
            stem, i = orig, 2
            while f"{stem}-{i}" in taken:
                i += 1
            orig = f"{stem}-{i}"
        alias[n.get("id") if isinstance(n.get("id"), str) else ""] = orig
        final_ids.add(orig)
        kept.append({"id": orig, "parent": parent, "title": title, "explain": str(n.get("explain", "") or "")})
    out["add"] = kept
    if isinstance(out.get("at"), str):
        out["at"] = alias.get(out["at"], out["at"])
    point = out.get("point")
    if isinstance(point, str):
        out["point"] = point.strip()[:MAX_POINT_LEN]
    return out


def _list(value) -> list:
    return value if isinstance(value, list) else []


def validate_script(script: list[dict], known_nodes: set[str], known_terms: set[str],
                    max_sentence: int | None = None) -> list[str]:
    """逐条检查回放脚本，返回错误列表；空列表表示全部合格。"""
    errors: list[str] = []
    seen_ids: set[str] = set()
    next_start = 0
    for i, entry in enumerate(script):
        tag = f"第 {i + 1} 条指令"
        if not isinstance(entry, dict):
            errors.append(f"{tag}: 不是对象")
            continue
        known = known_nodes | seen_ids  # 包括前面指令里新增的节点
        s = entry.get("s")
        ok_range = (isinstance(s, list) and len(s) == 2
                    and all(isinstance(x, int) for x in s) and s[0] <= s[1])
        if not ok_range:
            errors.append(f"{tag}: s 应为 [起始句, 结束句]")
            continue
        if s[0] != next_start:
            errors.append(f"{tag}: 应从第 {next_start} 句开始，实际是第 {s[0]} 句")
        if max_sentence is not None and s[1] > max_sentence:
            errors.append(f"{tag}: 结束句 {s[1]} 超出转写范围")
        next_start = s[1] + 1

        local: set[str] = set()
        errors += _check_common(entry, known, known_terms, local, tag)
        seen_ids |= local
    return errors


def normalize(entry: dict) -> dict:
    """把一条合格指令整理成发给页面的样子。"""
    return {
        "at": entry.get("at"),
        "point": entry.get("point", ""),
        "add": [
            {"id": n["id"], "parent": n["parent"], "title": n["title"], "explain": n.get("explain", "")}
            for n in entry.get("add") or [] if isinstance(n, dict)
        ],
        "terms": list(entry.get("terms") or []),
        "relations": [
            {"kind": r["kind"], "text": r["text"]} for r in entry.get("relations") or []
            if isinstance(r, dict)
        ],
    }


class Brain:
    """大脑接口。think() 返回一条合格的指令，或 None（表示这次放弃）。"""
    name = "none"

    def ping(self) -> tuple[bool, str]:
        return False, "还没有选择大脑"

    def think(self, context: dict) -> tuple[dict | None, dict]:
        """返回 (指令, 统计信息)。"""
        return None, {"ms": 0, "error": "这个大脑不会思考"}


def parse_json_object(raw: str) -> dict:
    """把模型的回答解析成一个 JSON 对象。容忍 ``` 代码块和前后多出来的话。"""
    text = (raw or "").strip()
    candidates = [text]
    if "```" in text:
        parts = text.split("```")
        candidates.append(parts[1].split("\n", 1)[-1] if len(parts) > 1 else text)
    first, last = text.find("{"), text.rfind("}")
    if first >= 0 and last > first:
        candidates.append(text[first:last + 1])
    for candidate in candidates:
        try:
            entry = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(entry, dict):
            return entry
    raise ValueError("回答里没有 JSON 对象")


class ChatBrain(Brain):
    """“调用一次，不合格就把错误告诉它重试一次”的流程。各种对话式接口共用。"""

    system_prompt = SYSTEM_PROMPT

    def _chat(self, messages: list[dict], num_predict: int = 600) -> tuple[str, dict]:
        raise NotImplementedError

    def think(self, context: dict) -> tuple[dict | None, dict]:
        # known_nodes / known_terms / titles 只用于本地校验和修补，不发给模型（大纲和术语表里已经有）
        visible = {k: v for k, v in context.items() if k not in ("known_nodes", "known_terms", "titles")}
        user = json.dumps(visible, ensure_ascii=False)
        stats = {"ms": 0, "attempts": 0, "error": ""}
        messages = [{"role": "system", "content": self.system_prompt},
                    {"role": "user", "content": user}]
        for attempt in (1, 2):
            t0 = time.time()
            stats["attempts"] = attempt
            raw = ""
            try:
                raw, timing = self._chat(messages)
                for key in ("read_tokens", "read_ms", "write_tokens", "write_ms", "load_ms"):
                    stats[key] = stats.get(key, 0) + timing.get(key, 0)
                entry = parse_json_object(raw)
            except ValueError as exc:
                # 回答里没有 JSON（多半是输出太长被截断，或者夹了太多解释）：让它重做一次
                stats["error"] = f"返回的不是合法 JSON：{exc}"
                stats["ms"] += round((time.time() - t0) * 1000)
                if attempt == 2:
                    break
                if raw.strip():
                    messages.append({"role": "assistant", "content": raw})
                messages.append({"role": "user", "content": "上面的输出里没有合法的 JSON 对象。请只输出一个完整的 JSON 对象，不要输出任何别的文字，不要解释。"})
                continue
            except (urllib.error.URLError, OSError) as exc:
                stats["error"] = f"调用失败：{_short_error(exc)}"
                stats["ms"] += round((time.time() - t0) * 1000)
                break
            stats["ms"] += round((time.time() - t0) * 1000)
            entry = repair_instruction(entry, set(context["known_nodes"]), set(context["known_terms"]), context.get("titles"))
            errors = validate_instruction(entry, set(context["known_nodes"]), set(context["known_terms"]))
            if not errors:
                return entry, stats
            stats["error"] = "；".join(errors[:4])
            messages.append({"role": "assistant", "content": json.dumps(entry, ensure_ascii=False)})
            messages.append({"role": "user", "content": "上面的输出不合格：" + stats["error"] + "。请修正后重新输出完整的 JSON。"})

        return None, stats


def _short_error(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return f"服务商返回 {exc.code}：{_body(exc.read())}"
    return str(getattr(exc, "reason", exc))[:200]


def _auth_hint(code: int) -> str:
    return {401: "密钥不对或没有权限", 403: "密钥没有权限，或这个账号不能从所在地区访问", 404: "地址不对，或没有这个模型"}.get(code, "")


def _body(raw: bytes) -> str:
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return raw.decode("utf-8", "replace")[:200]
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])[:200]
        if isinstance(err, str):
            return err[:200]
        if data.get("message"):
            return str(data["message"])[:200]
    return json.dumps(data, ensure_ascii=False)[:200]


class OllamaBrain(ChatBrain):
    """本地轻量模型，通过 Ollama 的接口调用。"""
    name = "ollama"

    def __init__(self, url: str = "http://localhost:11434", model: str = ""):
        self.url = url.rstrip("/")
        self.model = model
        if not self.model:  # 没选模型时用 Ollama 里现有的第一个，免得每次调用都被拒绝
            try:
                names = self.models()
                self.model = names[0] if names else ""
            except OSError:
                pass

    def ping(self) -> tuple[bool, str]:
        try:
            names = self.models()
            if not names:
                return False, "Ollama 里没有任何模型，请先拉取一个模型"
            if self.model and not any(n == self.model or n.split(":")[0] == self.model for n in names):
                return False, f"Ollama 里没有模型 {self.model}，现有：{', '.join(names)}"
            return True, f"已连接，模型 {self.model or names[0]}"
        except urllib.error.URLError as exc:
            return False, f"连不上 Ollama（{self.url}）：{exc.reason}"
        except (OSError, ValueError) as exc:
            return False, f"Ollama 接口异常：{exc}"

    def models(self) -> list[str]:
        try:
            with urllib.request.urlopen(f"{self.url}/api/tags", timeout=5) as res:
                return [m.get("name", "") for m in json.loads(res.read().decode("utf-8")).get("models", [])]
        except (urllib.error.URLError, OSError, ValueError):
            return []

    def _chat(self, messages: list[dict], num_predict: int = 600) -> tuple[str, dict]:
        """返回 (模型的回答, 计时)。计时里有读题和作答各自的 token 数与耗时，用来判断慢在哪。"""
        payload = json.dumps({
            "model": self.model,
            "messages": messages,
            "stream": False,
            "format": "json",
            "think": False,
            "keep_alive": "30m",  # 上课期间别把模型卸掉，否则每次都要重新加载
            "options": {"temperature": 0.2, "num_predict": num_predict},
        }).encode("utf-8")
        req = urllib.request.Request(f"{self.url}/api/chat", data=payload,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=180) as res:
            data = json.loads(res.read().decode("utf-8"))
        ns = 1_000_000
        timing = {
            "read_tokens": data.get("prompt_eval_count", 0),
            "read_ms": round(data.get("prompt_eval_duration", 0) / ns),
            "write_tokens": data.get("eval_count", 0),
            "write_ms": round(data.get("eval_duration", 0) / ns),
            "load_ms": round(data.get("load_duration", 0) / ns),
        }
        return data.get("message", {}).get("content", ""), timing


# 常见的 OpenAI 兼容服务商。地址按各家文档填写；模型名各家经常改，所以由使用者自己填。
CLOUD_PRESETS = {
    "deepseek": {"label": "DeepSeek", "url": "https://api.deepseek.com/v1", "example": "deepseek-chat"},
    "qwen": {"label": "通义千问（阿里云百炼）", "url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "example": "qwen-plus"},
    "glm": {"label": "智谱 GLM", "url": "https://open.bigmodel.cn/api/paas/v4", "example": "glm-4.7-flash"},
    "siliconflow": {"label": "硅基流动 SiliconFlow", "url": "https://api.siliconflow.cn/v1", "example": "XingChenAGI/Xing4.0-29B"},
    "kimi": {"label": "Kimi（月之暗面）", "url": "https://api.moonshot.cn/v1", "example": "moonshot-v1-8k"},
    "doubao": {"label": "豆包（火山方舟）", "url": "https://ark.cn-beijing.volces.com/api/v3", "example": "填控制台里的接入点 ID 或模型 ID"},
    "openai": {"label": "OpenAI", "url": "https://api.openai.com/v1", "example": "gpt-4o-mini"},
    "custom": {"label": "自定义（OpenAI 兼容）", "url": "", "example": "模型名"},
}


class CloudBrain(ChatBrain):
    """云端大模型，OpenAI 兼容的对话接口。使用者自己填地址、密钥和模型名，费用走使用者自己的账号。"""
    name = "cloud"

    def __init__(self, url: str = "", key: str = "", model: str = ""):
        self.url = url.rstrip("/")
        self.key = key
        self.model = model
        self.json_mode = True  # 先用 JSON 模式；服务商不认这个参数时自动去掉

    def _headers(self) -> dict:
        return {"Content-Type": "application/json", "Authorization": f"Bearer {self.key}"}

    def ping(self) -> tuple[bool, str]:
        if not self.url or not self.model:
            return False, "请填接口地址和模型名"
        if not self.key:
            return False, "请填 API 密钥"
        # 先读模型列表：不花钱，也能顺便核对密钥和模型名。服务商不提供列表时，再发一条最短的对话。
        try:
            ids = self.models()
        except urllib.error.HTTPError as exc:
            return False, f"服务商返回 {exc.code}：{_auth_hint(exc.code)}；{_body(exc.read())}".strip("：；")
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return False, f"连不上 {self.url}：{_short_error(exc)}"
        if ids:
            if self.model not in ids:
                return False, f"服务商的模型列表里没有 {self.model}，例如：{'、'.join(ids[:5])}"
            return True, f"已连接，模型 {self.model}"
        t0 = time.time()
        try:
            self._request({"model": self.model, "max_tokens": 5, "stream": False,
                           "messages": [{"role": "user", "content": "只回复 ok"}]}, timeout=20)
            return True, f"已连接，模型 {self.model}，响应 {time.time() - t0:.1f} 秒"
        except urllib.error.HTTPError as exc:
            return False, f"服务商返回 {exc.code}：{_auth_hint(exc.code)}；{_body(exc.read())}".strip("：；")
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return False, f"连不上 {self.url}：{_short_error(exc)}"

    def models(self) -> list[str]:
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{self.url}/models", headers=self._headers()), timeout=10) as res:
                data = json.loads(res.read().decode("utf-8"))
            ids = sorted(m.get("id") for m in data.get("data", []) if isinstance(m, dict) and m.get("id"))
            return ids[:200]
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                exc.read()
                return []  # 这家服务商不提供模型列表，不算错
            raise
        except (urllib.error.URLError, OSError, ValueError):
            return []

    def _request(self, payload: dict, timeout: int) -> tuple[str, dict]:
        req = urllib.request.Request(f"{self.url}/chat/completions", data=json.dumps(payload).encode("utf-8"),
                                     headers=self._headers())
        with urllib.request.urlopen(req, timeout=timeout) as res:
            data = json.loads(res.read().decode("utf-8"))
        choice = (data.get("choices") or [{}])[0]
        return (choice.get("message") or {}).get("content") or "", data.get("usage") or {}

    def _chat(self, messages: list[dict], num_predict: int = 600) -> tuple[str, dict]:
        payload = {"model": self.model, "messages": messages, "stream": False,
                   "temperature": 0.2, "max_tokens": num_predict}
        if self.json_mode:
            payload["response_format"] = {"type": "json_object"}
        t0 = time.time()
        try:
            content, usage = self._request(payload, timeout=120)
        except urllib.error.HTTPError as exc:
            if exc.code in (400, 422) and self.json_mode:
                exc.read()
                self.json_mode = False
                payload.pop("response_format", None)
                content, usage = self._request(payload, timeout=120)
            else:
                raise
        ms = round((time.time() - t0) * 1000)
        return content, {"read_tokens": usage.get("prompt_tokens", 0), "write_tokens": usage.get("completion_tokens", 0),
                         "read_ms": 0, "write_ms": 0, "load_ms": 0, "total_ms": ms}


class MissingBrain(Brain):
    def __init__(self, label: str):
        self.name = "missing"
        self.label = label

    def ping(self) -> tuple[bool, str]:
        return False, f"{self.label} 还没有接入。现在可以选本地模型（Ollama）或云端大模型。"

    def think(self, context: dict) -> tuple[dict | None, dict]:
        return None, {"ms": 0, "error": f"{self.label} 还没有接入"}


BRAINS = ("none", "ollama", "agent", "cloud")


def make_brain(engine: str, url: str = "", model: str = "", key: str = "") -> Brain:
    if engine == "ollama":
        return OllamaBrain(url or "http://localhost:11434", model)
    if engine == "cloud":
        return CloudBrain(url, key, model)
    if engine == "agent":
        return MissingBrain("你的 agent")
    return Brain()
