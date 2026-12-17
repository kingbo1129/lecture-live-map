"""上传课件 → 课程包。

规则部分不需要大脑：抽出每页文字和标题，按书签、章节页或固定页数分章，每页再算出关键词和口语常用词，
并抽一份术语表。有可用的大脑时，再让它补术语解释和容易听错的写法。
课件缩略图：PDF 直接渲染；PPT、Word 没有渲染器，就画一张写着标题和要点的卡片。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

GROUP_PAGES = 8           # 没有书签也没有章节页时，每几页算一章；一章太长时也按这个页数切二级小节
SUBSPLIT_ABOVE = 18      # 一章超过这么多页就切成二级小节
KEYWORDS_PER_PAGE = 8
SOFT_PER_PAGE = 8
MAX_TITLE = 36
MAX_LINE = 70

STOP_ZH = set("""的 了 是 在 和 与 及 或 等 这 那 这个 那个 我们 你们 可以 一个 一些 这些 那些 以及 就是 如果 那么 所以 因为 但是 然后 进行 通过 使用 不是 可能 或者 没有 对于 关于 由于 从而 并且 而且 还有 其中 这里 什么 怎么 如何 需要 已经 各种 比如 例如 注意 问题 方法 情况 方面 部分 内容 方式 这样 非常 更多 不同 其他 之后 今天 老师 同学 大家 一下 还是 以及 需 要求 时间 结果 目标 过程 关系 特点 主要 常用 简单 重要 实际 当前 整体 直接 具体 明显 一般 通常 往往 数据 模型 工具 应用 实现 步骤 本章 小节 小结 算法 流程 介绍 说明 概述 总结 目的 用途""".split())
STOP_EN = set("""the of and or to in for with on at by from as is are was be been this that these those it its an a we you they he she not can will may should would could into about more most other some such than then there their our your also which who when where what how why all any each new old use used using based given big small correct warning note example examples model models only look good best better bad one two three first second third see different same high low large many often sometimes very never well way also per vs e.g i.e etc make made find show shown shown following based called call called given take taken get got keep kept work works working run running file files list table
if so no yes do does did has have had automatically optimization network networks neural support photo tree trees record records learn cross values value nearest neighbors attribute attributes feature features label labels class classes vector machine machines learning training set learning training test selection parameter value function problem method example output input number result feature sample machine algorithm class type case way step point part figure table page note chapter slide user application performance error rate weight vector matrix tool task tool process product system tool tool""".split())

LATIN = re.compile(r"[A-Za-z][A-Za-z0-9\+\-\.]{1,23}[A-Za-z0-9]|[A-Za-z]{2,}")
NUMBER_ONLY = re.compile(r"^[\d\s.\-%:/]+$")
CJK = re.compile(r"[\u4e00-\u9fff]")
ZH_RUN = re.compile(r"[\u4e00-\u9fff]+")


@dataclass
class PageText:
    n: int
    title: str
    lines: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    @property
    def body_len(self) -> int:
        return sum(len(x) for x in self.lines)


@dataclass
class Deck:
    kind: str                 # pdf / pptx / docx
    title: str
    pages: list[PageText]
    source: Path
    toc: list[tuple[int, str, int]] = field(default_factory=list)   # (层级, 标题, 起始页)
    dividers: set[int] = field(default_factory=set)                  # 被当作章节起点的“只有标题”的页


# ---------- 抽取 ----------

def extract(path: Path) -> Deck:
    ext = path.suffix.lower()
    if ext == ".pdf":
        return _extract_pdf(path)
    if ext == ".pptx":
        return _extract_pptx(path)
    if ext == ".docx":
        return _extract_docx(path)
    raise ValueError("只支持 PDF、PPTX（.pptx）、Word（.docx）。旧版 .ppt 和 .doc 请先另存为新格式")


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text or "")).strip()


def _drop_repeats(pages: list[PageText]) -> None:
    """每一页都出现的短文字（页眉、页脚、课程名）和单独的页码不算内容。"""
    counts: dict[str, int] = {}
    for p in pages:
        for line in {x for x in p.lines if len(x) <= 30}:
            counts[line] = counts.get(line, 0) + 1
    common = {line for line, c in counts.items() if len(pages) >= 4 and c >= max(3, int(len(pages) * 0.6))}
    for p in pages:
        p.lines = [x for x in p.lines if x not in common and not NUMBER_ONLY.match(x)]


def _bookmark_title(name: str) -> str:
    """PowerPoint 导出的书签是“幻灯片 3: 标题”“Slide 3: Title”，去掉前面的编号。"""
    return _clean(re.sub(r"^(幻灯片|Slide|Slideshow|Page)\s*\d+\s*[:：.\-]?\s*", "", name, flags=re.I))


def _extract_pdf(path: Path) -> Deck:
    import pymupdf

    doc = pymupdf.open(path)
    bookmarks: dict[int, str] = {}
    toc: list[tuple[int, str, int]] = []
    for level, name, pno in doc.get_toc() or []:
        name = _clean(name)
        if not name or not 1 <= pno <= len(doc):
            continue
        title = _bookmark_title(name)
        bookmarks.setdefault(pno, title)
        toc.append((min(level, 3), title[:MAX_TITLE], pno))
    # 逐页都有一个书签（PowerPoint 导出的 PDF 常这样）：书签只用来取标题，章节另外判断
    if len(bookmarks) >= len(doc) * 0.6:
        toc = []
    pages: list[PageText] = []
    for i, page in enumerate(doc, start=1):
        lines: list[tuple[float, float, str]] = []  # (字号, y, 文字)
        for block in page.get_text("dict").get("blocks", []):
            for line in block.get("lines", []):
                size = max((s["size"] for s in line.get("spans", [])), default=0)
                text = _clean("".join(s["text"] for s in line.get("spans", [])))
                if text:
                    lines.append((size, line["bbox"][1], text))
        lines.sort(key=lambda x: x[1])
        title, head_ids, body = "", set(), []
        if lines:
            top_font = max(l[0] for l in lines)
            head = [l for l in lines if l[0] >= top_font - 0.6][:2]
            title = _clean(" ".join(l[2] for l in head))[:MAX_TITLE] or lines[0][2][:MAX_TITLE]
            head_ids = {id(l) for l in head}
        body = [l[2] for l in lines if id(l) not in head_ids]
        if bookmarks.get(i):
            # 书签里的标题更干净：把正文里重复的那行去掉
            label = bookmarks[i]
            if title and (label.startswith(title) or title.startswith(label)):
                body = [x for x in body if not (x.startswith(title) or title.startswith(x))]
                head_ids = set()
            title = label
        pages.append(PageText(i, title, body))
    _drop_repeats(pages)
    meta = _clean(doc.metadata.get("title") or "")
    cover_text = " ".join([pages[0].title] + pages[0].lines[:3]) if pages else ""
    if not meta or not any(w in cover_text for w in re.findall(r"[A-Za-z]{4,}|[\u4e00-\u9fff]{2,}", meta)[:6]):
        meta = ""  # 元数据里的标题是模板残留，和封面对不上
    title = meta or (pages[0].title if pages else "") or path.stem
    return Deck("pdf", title[:60], pages, path, toc)


def _extract_pptx(path: Path) -> Deck:
    A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
    with zipfile.ZipFile(path) as z:
        names = sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                       key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
        pages: list[PageText] = []
        for i, name in enumerate(names, start=1):
            root = ET.fromstring(z.read(name))
            title, body, first = "", [], ""
            for sp in root.iter(P + "sp"):
                paras = [_clean("".join(t.text or "" for t in para.iter(A + "t"))) for para in sp.iter(A + "p")]
                paras = [x for x in paras if x]
                if not paras:
                    continue
                first = first or paras[0]
                ph = next(sp.iter(P + "ph"), None)
                kind = ph.get("type") if ph is not None else None
                if kind in ("title", "ctrTitle") and not title:
                    title, body = paras[0][:MAX_TITLE], body + paras[1:]
                elif ph is not None and kind is None and not title and len(paras[0]) <= MAX_TITLE:
                    title, body = paras[0][:MAX_TITLE], body + paras[1:]  # 旧式版式里不带类型的占位符就是标题
                else:
                    body += paras
            if not title and len(first) <= MAX_TITLE:
                title, body = first, [x for x in body if x != first]
            pages.append(PageText(i, title, body))
        sections = _pptx_sections(z, len(names))
    return Deck("pptx", _clean(path.stem)[:60], pages, path, sections)


def _pptx_sections(z: zipfile.ZipFile, slide_count: int) -> list[tuple[int, str, int]]:
    """新版 PPT 的“分节”。没有就返回空。"""
    P14 = "{http://schemas.microsoft.com/office/powerpoint/2010/main}"
    R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
    try:
        rels = ET.fromstring(z.read("ppt/_rels/presentation.xml.rels"))
        by_rid = {r.get("Id"): (r.get("Target") or "") for r in rels}
        pres = ET.fromstring(z.read("ppt/presentation.xml"))
        order = [Path(by_rid.get(s.get(R + "id"), "")).name.lower()
                 for s in pres.iter("{http://schemas.openxmlformats.org/presentationml/2006/main}sldId")]
        index_of = {name: i for i, name in enumerate(order, start=1) if name}
        out = []
        for sec in pres.iter(P14 + "section"):
            name_el, ids = sec.find(P14 + "name"), [s.get(R + "id") for s in sec.iter(P14 + "sldId")]
            nums = [index_of.get(Path(by_rid.get(i, "")).name.lower()) for i in ids]
            nums = [x for x in nums if x]
            if name_el is not None and _clean(name_el.text or "") and nums:
                out.append((1, _clean(name_el.text)[:MAX_TITLE], min(nums)))
        return sorted(out, key=lambda x: x[2])
    except (KeyError, ET.ParseError, AttributeError):
        return []


def _docx_heading(para, text: str) -> int:
    """这一段是不是标题、是几级：先看样式（heading 1、标题 1），没有样式就看“加粗的大字”或编号（一、3.1、第X章）。"""
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    style = next(para.iter(W + "pStyle"), None)
    sid = (style.get(W + "val") or "") if style is not None else ""
    m = re.fullmatch(r"(?i)heading\s*([1-9])|标题\s*([1-9])", sid)
    if m:
        return int(m.group(1) or m.group(2))
    if sid in ("1", "2", "3") and len(text) <= MAX_TITLE:
        return int(sid)  # 中文版 Word 的样式编号
    if len(text) > MAX_TITLE + 6 or next(para.iter(W + "tbl"), None) is not None:
        return 0
    sizes = [int(v.get(W + "val")) for v in para.iter(W + "sz") if (v.get("val") or "").isdigit()]
    bold = sum(1 for r in para.iter(W + "r") if next(r.iter(W + "b"), None) is not None and "".join(t.text or "" for t in r.iter(W + "t")).strip())
    numbered = re.match(r"^(第[一二三四五六七八九十\d]+[章节讲部]|[一二三四五六七八九十]+、)", text) and 1 or \
        (re.match(r"^\d+\.\d+", text) and 2)
    if bold and (max(sizes, default=0) >= 26 or numbered):
        return numbered or (1 if max(sizes, default=0) >= 30 else 2)
    return 0


def _extract_docx(path: Path) -> Deck:
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read("word/document.xml"))
        toc: list[tuple[int, str, int]] = []
        chunks: list[PageText] = []
        state = {"title": "", "lines": [], "len": 0}
        last_heading = ""

        def flush() -> None:
            if state["lines"] or state["title"]:
                chunks.append(PageText(len(chunks) + 1, state["title"] or "（无标题）", state["lines"]))
            state.update(title="", lines=[], len=0)

        for para in root.iter(W + "p"):
            text = _clean("".join(t.text or "" for t in para.iter(W + "t")))
            if not text:
                continue
            level = _docx_heading(para, text)
            if level:
                flush()
                state["title"] = text[:MAX_TITLE]
                last_heading = state["title"]
                toc.append((min(level, 3), state["title"], len(chunks) + 1))
            elif not state["title"]:
                state["title"] = text[:MAX_TITLE]
            else:
                if state["len"] >= 500:
                    flush()
                    state["title"] = f"{last_heading}（续）"
                state["lines"].append(text)
                state["len"] += len(text)
        flush()
    return Deck("docx", _clean(path.stem)[:60], chunks, path, toc)


# ---------- 关键词 ----------

_jieba = None
# 常见的课程用语，分词词典里容易切碎的先登记上；课件的标题也会在运行时加进去
LEXICON = """过拟合 欠拟合 交叉验证 超参数 训练集 测试集 验证集 决策树 支持向量机 朴素贝叶斯 神经网络 人工神经网络
特征值 特征向量 损失函数 梯度下降 泛化能力 决策边界 超平面 核函数 聚类分析 逻辑回归 线性回归 概率模型
数据挖掘 机器学习 深度学习 强化学习 监督学习 无监督学习 半监督 迁移学习 随机森林 维度灾难 特征选择
样本空间 类别标签 混淆矩阵 准确率 召回率 精确度 熵 信息增益 划分标准 剪枝处理 叶子节点 训练阶段
测试阶段 应用阶段 输入层 隐藏层 输出层 激活函数 权重更新 反向传播 学习率 批量大小 迭代次数 早停法
正则化 嵌套交叉验证 网格搜索 随机搜索 布尔搜索 启发式搜索 生成模型 判别模型 参数模型 非参数 近邻算法
距离度量 欧氏距离 曼哈顿 余弦相似度 一句话解释 举个例子 注意事项 适用场景""".split()


def _tokens(text: str) -> list[str]:
    """中文用 jieba 分词，英文和数字按词切。"""
    global _jieba
    if _jieba is None:
        import jieba  # 延迟导入：第一次要加载词典

        _jieba = jieba
        for w in LEXICON:
            _jieba.add_word(w, freq=2000)
    out = []
    for part in re.split(r"[^A-Za-z0-9\u4e00-\u9fff\+\.]+", text):
        if CJK.search(part):
            out += [w for w in _jieba.lcut(part) if len(w) >= 2]
        out += [w for w in LATIN.findall(part) if len(w) >= 2]
    return [w for w in out if not NUMBER_ONLY.match(w) and w.lower() not in STOP_EN and w not in STOP_ZH]


def _learn_titles(pages: list[PageText]) -> None:
    """标题里的词（“超平面与间隔”“幂指数语料库”）先告诉分词器，正文里就不会被切碎。"""
    _tokens("预热")
    for p in pages:
        for part in re.split(r"[^\u4e00-\u9fff]+", p.title or ""):
            for m in ZH_RUN.finditer(part):
                run = m.group(0)
                if 3 <= len(run) <= 8:
                    _jieba.add_word(run, freq=1200)  # 整个标题短语
                for i in range(len(run)):  # 标题短语里连续的 3 到 5 个字也可能是词：交叉验证、支持向量机
                    for n in (3, 4, 5):
                        if i + n <= len(run):
                            _jieba.add_word(run[i:i + n], freq=600)
                break


def _term_table(pages: list[PageText]) -> tuple[dict[int, dict], dict[str, int], dict[str, int], dict[str, set[int]]]:
    """每一页的关键词（这页特有）和口语常用词（这页常出现）；顺便给出全局词频和分布，术语表也用。"""
    _learn_titles(pages)
    counts = []
    for p in pages:
        c: dict[str, int] = {}
        for w in _tokens(p.title + "。" + p.text):
            c[w] = c.get(w, 0) + 1
        counts.append(c)
    n = max(1, len(pages))
    df: dict[str, int] = {}
    in_page: dict[str, set[int]] = {}
    tf: dict[str, int] = {}
    for p, c in zip(pages, counts):
        for w, k in c.items():
            df[w] = df.get(w, 0) + 1
            tf[w] = tf.get(w, 0) + k
            in_page.setdefault(w, set()).add(p.n)
    common = {w for w, d in df.items() if d >= max(4, n * 0.6)}  # 大部分页都有的词，区分不了章节
    out = {}
    for p, c in zip(pages, counts):
        scored = []
        for w, k in c.items():
            if w in common or len(w) > 24:
                continue
            # 两个字的中文词只出现一次多半是碎屑（“太小”“容易”），除非它就在标题里
            if len(w) == 2 and CJK.search(w) and k == 1 and w not in p.title:
                continue
            boost = 1.5 if not CJK.search(w) else (1.2 if len(w) >= 3 else 1.0)
            scored.append((round(k * math.log2(1 + n / df[w]) * boost, 9), k, w))  # 取 9 位小数，和网页版排序一致
        scored.sort(key=lambda x: (-x[0], -x[1], x[2]))
        keywords = [w for s, k, w in scored[:KEYWORDS_PER_PAGE]]
        soft = [w for s, k, w in sorted(scored, key=lambda x: (-x[1], -x[0]))[:SOFT_PER_PAGE] if w not in keywords]
        out[p.n] = {"keywords": keywords, "soft": soft}
    return out, tf, df, in_page


# ---------- 术语表 ----------

def _first_sentence(text: str, term: str) -> str:
    idx = text.find(term)
    if idx < 0:
        return ""
    # 术语前面没有句读时从全文开头取（rfind 找不到返回 -1，不能直接拿它当位置）
    before = [text.rfind(p, 0, idx) for p in "。！？；\n"]
    start = max(before) + 1 if before and max(before) >= 0 else 0
    ends = [i for i in (text.find(p, idx + len(term)) for p in "。！？；\n") if i >= 0]
    return text[start:(min(ends) + 1 if ends else len(text))].strip()[:MAX_LINE]


def _glossary(pages: list[PageText], tf: dict[str, int], in_page: dict[str, set[int]]) -> list[dict]:
    """规则抽取：英文名、和英文名写在一起的中文名（支持向量机（SVM））、多处出现的中文专业词。"""
    full = "\n".join(p.title + "\n" + p.text for p in pages)
    terms: dict[str, dict] = {}
    for p in pages:
        for m in re.finditer(r"\b([A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,}){1,3})\b", p.title + "\n" + p.text):
            in_page.setdefault(m.group(1), set()).add(p.n)

    def add(term_id: str, zh: str, en: str) -> None:
        if term_id not in terms and (zh or en):
            terms[term_id] = {"id": term_id, "zh": zh, "en": en, "gloss": _first_sentence(full, zh or en),
                              "pages": sorted(in_page.get(zh, set()) | in_page.get(en, set()))[:12], "mishearings": []}

    for m in re.finditer(r"([\u4e00-\u9fff]{2,10})\s*[（(]\s*([A-Za-z][A-Za-z0-9\-\+]{0,11})\s*[）)]", full):
        if m.group(2).lower() not in STOP_EN:
            add("t-" + m.group(2).lower(), m.group(1), m.group(2))
    for m in re.finditer(r"\b([A-Za-z][A-Za-z0-9\-\+]{1,11})\s*[（(]\s*([\u4e00-\u9fff]{2,10})\s*[）)]", full):
        if m.group(1).lower() not in STOP_EN:
            add("t-" + m.group(1).lower(), m.group(2), m.group(1))
    # 首字母大写的英文短语才是术语（Logistic Regression、Random Forest）；单独的 Logistic、Random 是切碎的碎片
    phrase_words: dict[str, int] = {}
    for m in re.finditer(r"\b([A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,}){1,3})\b", full):
        phrase = m.group(1)
        if " " in phrase:
            tf[phrase] = tf.get(phrase, 0) + 1
            for word in phrase.split():
                phrase_words[word] = phrase_words.get(word, 0) + 1
    single_cap = {w for w in phrase_words if not CJK.search(w) and len(re.findall(re.escape(w), full)) <= phrase_words[w] * 1.25}
    # 单独的形容词（Logistic、Dimensionality）总是紧挨着另一个英文词：也是碎片
    for m in re.finditer(r"\b([A-Z][a-z]{2,})\b", full):
        w = m.group(1)
        start, end = m.start(), m.end()
        total = len(re.findall(re.escape(w), full))
        adjacent = len(re.findall(r"\b[A-Za-z]+\s+" + re.escape(w) + r"\b|" + re.escape(w) + r"\s+[A-Za-z]+\b", full))
        if not CJK.search(w) and total and adjacent >= total * 0.8 and len(re.findall(r"[\u4e00-\u9fff]\s*" + re.escape(w), full)) == 0:
            single_cap.add(w)
    for w, count in sorted(tf.items(), key=lambda x: (-x[1], x[0])):
        if len(terms) >= 40 or CJK.search(w) or count < 2 or len(in_page.get(w, ())) < 2:
            continue
        if w in single_cap:
            continue
        # “tree”“support”“record”这种普通英文单词，在课文里多半是小写：不是术语。首字母大写的（Validation）和缩写才算
        if not (w.isupper() or len(w) >= 12) and len(re.findall(re.escape(w.lower()), full)) >= len(re.findall(re.escape(w), full)) * 0.5:
            continue
        add("t-" + w.lower(), "", w)
    for w, count in sorted(tf.items(), key=lambda x: (-x[1], x[0])):
        if len(terms) >= 60 or not CJK.search(w) or not (3 <= len(w) <= 8) or count < 3 or len(in_page.get(w, ())) < 3:
            continue
        if any(t["zh"] and (w in t["zh"] or t["zh"] in w) for t in terms.values()):
            continue
        add("t-" + hashlib.md5(w.encode()).hexdigest()[:8], w, "")
    return list(terms.values())


# ---------- 组装 ----------

def _slug(text: str) -> str:
    return re.sub(r"[^0-9A-Za-z]+", "-", unicodedata.normalize("NFKD", text)).strip("-").lower() or "course"


def _pick_dividers(found: list[PageText], gap: int = 3) -> list[PageText]:
    """候选章节页里有的挨得太近（一张内容页也只有标题）。挑出页码至少隔 gap 页、总数最多的一组；
    标题里没有出现过的新词（新章节才有的新名词）的页优先。"""
    if len(found) < 2:
        return found
    seen: set[str] = set()
    weights = []
    for p in found:
        words = {w.lower() for w in re.findall(r"[A-Za-z]{3,}", p.title)}
        weights.append(1.0 if (words & seen) else 1.5)
        seen |= words
    n = len(found)
    best = [0.0] * (n + 1)
    keep = [False] * n
    for i in range(1, n + 1):
        j = i - 1
        while j > 0 and found[j - 1].n > found[i - 1].n - gap:
            j -= 1
        with_i, without = weights[i - 1] + best[j], best[i - 1]
        best[i] = max(with_i, without)
    i = n
    while i > 0:
        j = i - 1
        while j > 0 and found[j - 1].n > found[i - 1].n - gap:
            j -= 1
        if weights[i - 1] + best[j] >= best[i - 1]:
            keep[i - 1] = True
            i = j
        else:
            i -= 1
    return [p for p, k in zip(found, keep) if k]


def _chapters(deck: Deck, pages: list[PageText]) -> tuple[list[tuple[int, str, int]], list[str]]:
    """章节的三个来源，依次尝试：书签或分节 → 章节页 → 按固定页数分组。

    章节页指“只有标题、几乎没有正文”的页：最可靠的是中英文对照的标题页（“SVM: Support Vector Machine 支持向量机”），
    每讲一节前先放一张；其次是任何只有标题的页。
    """
    if deck.toc:
        return deck.toc, []
    limit = max(3, len(pages) // 2)
    first = pages[0].n

    def spaced(found: list[PageText]) -> list[PageText]:
        chosen = _pick_dividers(found)
        return chosen if 2 <= len(chosen) <= limit else []

    bilingual = [p for p in pages if p.n != first and p.title and p.body_len <= 45
                 and CJK.search(p.title) and re.search(r"[A-Za-z]{3,}", p.title)]
    chosen = spaced(bilingual)
    if not chosen:
        plain = [p for p in pages if p.n != first and p.title and p.body_len <= 12]
        chosen = spaced(plain)
    if chosen:
        deck.dividers = {p.n for p in chosen}
        return [(1, p.title, p.n) for p in chosen], []
    out = [(1, p.title or f"第 {i + 1} 部分", p.n) for i, p in enumerate(pages) if i % GROUP_PAGES == 0]
    return out, ["课件没有书签，也没有找到章节页，按每几页一组划分章节，章节名取该组第一页的标题。"]


def build_package(deck: Deck, filename: str = "", teacher: str = "", language: str = "zh") -> tuple[dict, list[str]]:
    pages = [p for p in deck.pages if p.title or p.lines]
    if not pages:
        raise ValueError("这份课件里没有读到文字。如果是扫描件（图片版 PDF），需要先做文字识别")
    terms, tf, df, in_page = _term_table(pages)
    toc, warnings = _chapters(deck, pages)
    starts: list[tuple[int, str, int]] = []
    for level, name, start in toc:
        if (not starts or start > starts[-1][2]) and start <= pages[-1].n:
            starts.append((level, name, start))
    if not starts:
        starts = [(1, pages[0].title or "课程内容", pages[0].n)]
    # 第一个书签之前的页（封面、目录）不算正文，后面挂到第一章
    outline: list[dict] = []
    ranges: list[tuple[dict, int, int]] = []
    if starts[0][2] > pages[0].n + 1:  # 封面之后、第一章之前的页（算法地图、课程安排）单独成一章
        pre = {"id": "sec0", "title": "课程概览", "pages": [pages[1].n if len(pages) > 1 else pages[0].n, starts[0][2] - 1],
               "explain": "", "children": []}
        outline.append(pre)
        ranges.append((pre, pre["pages"][0], pre["pages"][1]))
    for i, (level, name, start) in enumerate(starts):
        end = starts[i + 1][2] - 1 if i + 1 < len(starts) else pages[-1].n
        node = {"id": f"sec{i + 1}", "title": name[:MAX_TITLE], "pages": [start, max(start, end)], "explain": "", "children": []}
        parent = outline[-1]["children"] if (level >= 2 and outline and outline[-1]["children"] is not None) else outline
        parent.append(node)
        ranges.append((node, start, end))
    for p in pages:
        if not p.lines and not p.title:
            continue
        owner = next((node["children"] for node, lo, hi in ranges if lo <= p.n <= hi), None)
        if owner is None:
            continue  # 第一个书签之前的页
        # 章节页本身和封面不单独占节点：章节标题已经是它的标题
        if p.n == pages[0].n or p.n in deck.dividers or (p.body_len == 0 and any(p.n == lo for _, lo, _ in ranges)):
            continue
        owner.append({"id": f"p{p.n}", "title": (p.title or f"第 {p.n} 页")[:MAX_TITLE], "pages": [p.n, p.n],
                      "explain": " ".join(p.lines[:2])[:MAX_LINE], "children": []})
    for node, _, _ in ranges:
        kids = node["children"]
        if len(kids) > SUBSPLIT_ABOVE:  # 一章太长，页面里翻不到底：按页数切成二级小节
            groups = [kids[i:i + GROUP_PAGES] for i in range(0, len(kids), GROUP_PAGES)]
            node["children"] = []
            for g in groups:
                first, last = g[0]["pages"][0], g[-1]["pages"][0]
                node["children"].append({"id": f"{node['id']}-{first}", "title": f"{g[0]['title'][:MAX_TITLE - 8]}"
                                         f"（第 {first}–{last} 页）"[:MAX_TITLE],
                                         "pages": [first, last], "explain": g[0]["explain"], "children": g})
        if not node["explain"]:
            node["explain"] = node["children"][0]["explain"] if node["children"] else ""
    outline = _compact(outline)
    if not outline:
        raise ValueError("没能从课件里整理出大纲")
    package = {
        "id": "up-" + _slug(filename or deck.title)[:24] + "-" + hashlib.md5(deck.source.read_bytes()).hexdigest()[:6],
        "title": deck.title[:60], "teacher": teacher, "language": language,
        "slide_count": pages[-1].n,
        "outline": outline,
        "glossary": _glossary(pages, tf, in_page),
        "pages": [{"n": p.n, "title": (p.title or f"第 {p.n} 页")[:MAX_TITLE],
                   "points": [x[:MAX_LINE] for x in ([p.title] if p.title else []) + p.lines[:4]], **terms[p.n]}
                  for p in pages],
    }
    return package, warnings


def _compact(nodes: list) -> list:
    """包了一层却只有一个孩子的章节，提上来。"""
    out = []
    for n in nodes:
        n["children"] = _compact(n["children"])
        if n["title"] in ("", "无标题", "（无标题）") and len(n["children"]) == 1:
            child = n["children"][0]
            child["id"] = n["id"]
            out.append(child)
        else:
            out.append(n)
    return out


# ---------- 缩略图 ----------

def render_cards(deck: Deck, out_dir: Path, width: int = 1100) -> None:
    """课件缩略图。PDF 直接渲染；PPT、Word 画一张写着标题和要点的文字卡片。"""
    import pymupdf

    out_dir.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open(deck.source) if deck.kind == "pdf" else None
    try:
        for i, p in enumerate(deck.pages, start=1):
            target = out_dir / f"p{i:02d}.png"
            if target.exists():
                continue
            if doc is not None:
                zoom = width / doc[i - 1].rect.width
                doc[i - 1].get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).save(target)
                continue
            card = pymupdf.open()
            page = card.new_page(width=595, height=335)
            page.insert_textbox(pymupdf.Rect(36, 28, 559, 110), f"{i}. {p.title}".strip(), fontsize=19, fontname="china-s")
            page.insert_textbox(pymupdf.Rect(36, 112, 559, 310), "\n".join(p.lines[:5])[:260], fontsize=12, fontname="china-s")
            page.get_pixmap(matrix=pymupdf.Matrix(width / 595, width / 595)).save(target)
            card.close()
    finally:
        if doc is not None:
            doc.close()


# ---------- 用大脑补充 ----------

def _parse(raw: str) -> dict:
    """模型的回答：正常的 JSON，或者被 ``` 包着，或者前后多了一句话。"""
    text = (raw or "").strip()
    first, last = text.find("{"), text.rfind("}")
    for candidate in (text, text[first:last + 1] if first >= 0 and last > first else ""):
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return {}



GLOSSARY_PROMPT = """你在帮一门课整理术语表。输入是这门课的课件里抽出来的术语，每个有 id、中文、英文和课件里第一次出现它的那句话。
请为每个术语补两样东西，只输出一个 JSON 对象：
{"terms": [{"id": "原 id", "gloss": "用一句话向初学者解释这个词，不超过 40 字", "mishearings": ["语音识别时可能把它听错的写法，2 到 4 个"]}]}
要求：
1. gloss 要讲清楚这个词在这门课里的意思，照抄课件原句不算解释。
2. mishearings 只写一类：英文缩写被语音识别拆开或读错的情况（KNN → “K and M”“K-M-N”，GPU → “G-P-U”）。这是真实会发生、正常话里又不会出现的写法。中文词听错了什么样猜不准，不要写；同义词、另一种叫法都不是听错。拿不准就给空列表。
3. 不是专业术语的（比如“方法”“数据”这种泛泛的词），gloss 写“不是术语”。
4. 只输出 JSON。"""


def enrich_glossary(package: dict, brain, batch: int = 12, stop=None) -> int:
    """让大脑补术语解释和误听写法。返回补充了多少条；大脑不可用时不报错，返回 0。

    stop：一个函数，返回 True 就停下（比如上课开始了，要把机器让给实时识别）。
    """
    if not hasattr(brain, "_chat") or not package["glossary"]:
        return 0
    done = 0
    for i in range(0, len(package["glossary"]), batch):
        if stop and stop():
            return done
        part = package["glossary"][i:i + batch]
        payload = [{"id": t["id"], "zh": t["zh"], "en": t["en"], "first": t["gloss"]} for t in part]
        try:
            raw, _ = brain._chat([{"role": "system", "content": GLOSSARY_PROMPT},
                                  {"role": "user", "content": json.dumps({"course": package["title"], "terms": payload}, ensure_ascii=False)}],
                                 num_predict=900)
            data = _parse(raw)
        except (ValueError, OSError):
            continue
        by_id = {t["id"]: t for t in part}
        for item in data.get("terms", []) if isinstance(data, dict) else []:
            term = by_id.get(item.get("id")) if isinstance(item, dict) else None
            if term is None:
                continue
            gloss = str(item.get("gloss", "")).strip()[:80]
            if gloss.startswith("不是术语"):
                term["gloss"] = "不是术语"
            elif gloss:
                term["gloss"] = gloss
            # 大脑猜的中文误听（“支持向量机器”“K 最近邻”）不可靠，有些还是同义词；只留“字母被拆开”这一类
            mis = [str(m).strip() for m in (item.get("mishearings") or []) if isinstance(m, str) and 0 < len(m.strip()) <= 16
                   and re.fullmatch(r"[A-Za-z](?:\s*(?:-|and|、)\s*[A-Za-z])+", m)]
            # 大脑给的写法不能全信：只有“字母被拆开”这种正常话里不会出现的（G-P-U）才自动替换，其余要看上下文
            term["mishearings"] = [{"wrong": m, "risk": "safe" if re.fullmatch(r"[A-Za-z](\s*-\s*[A-Za-z])+", m) else "context"}
                                   for m in mis[:4] if m not in (term["zh"], term["en"])]
            done += 1
    package["glossary"] = [t for t in package["glossary"] if not t["gloss"].startswith("不是术语")]
    return done


KEYWORDS_PROMPT = """你在帮一门课准备“课件定位”：上课时程序要根据老师说的话，判断他讲到了哪一页。
输入是课件每一页的标题、要点，以及程序从这一页文字里抽出的词（words）。请为每一页列出两组词，只输出一个 JSON 对象：
{"pages": [{"n": 页码, "keywords": ["这一页特有的词"], "soft": ["口语里常说的相关词"]}]}
要求：
1. keywords：3 到 8 个，是这一页特有的术语、名词、缩写、人名、例子（“决策树”“朴素贝叶斯”“欺诈检测”）。优先从 words 里挑出真正的词，照原样写，不要自己概括改写（要“树干”“轮子”，不要“推导模型”）。别的页也会讲的泛泛的词（“模型”“数据”“方法”）不要放。老师照着这一页讲课时，嘴里一定会说到这些词。
2. soft：3 到 6 个，老师讲这一页时可能用的口语说法、上位词或相关词（讲“准确率很难到 100%”时会说“经验”“例外”“错误率”）。它们不能单独用来定位，只用来补足。
3. 每个词 2 到 12 个字，用老师会说的写法，不要解释。只输出 JSON。"""


def enrich_keywords(package: dict, brain, batch: int = 10, stop=None) -> int:
    """让大脑为每页重写关键词和口语常用词。规则抽的词偏碎（“太大欠”“derive”），大脑写的才像老师嘴里会说的话。"""
    if not hasattr(brain, "_chat") or not package["pages"]:
        return 0
    done = 0
    pages = package["pages"]
    for i in range(0, len(pages), batch):
        if stop and stop():
            return done
        part = pages[i:i + batch]
        payload = [{"n": p["n"], "title": p["title"], "points": p["points"][:5],
                    "words": p["keywords"] + p["soft"]} for p in part]
        try:
            raw, _ = brain._chat([{"role": "system", "content": KEYWORDS_PROMPT},
                                  {"role": "user", "content": json.dumps({"course": package["title"], "pages": payload}, ensure_ascii=False)}],
                                 num_predict=1100)
            data = _parse(raw)
        except (ValueError, OSError):
            continue
        by_n = {p["n"]: p for p in part}
        for item in data.get("pages", []) if isinstance(data, dict) else []:
            page = by_n.get(item.get("n")) if isinstance(item, dict) else None
            if page is None:
                continue

            def words(key: str, cap: int) -> list[str]:
                out = []
                for w in item.get(key) or []:
                    w = str(w).strip()
                    if 1 < len(w) <= 12 and w not in out:
                        out.append(w)
                return out[:cap]

            # 大脑写的是它的概括，老师嘴里说的却是课件上的原词：两边合起来用
            model_kw = words("keywords", 8)
            rule_kw = [w for w in page["keywords"] if len(w) >= 2 and w not in model_kw][:3]
            if model_kw:
                page["keywords"] = (model_kw + rule_kw)[:8]
            model_soft = words("soft", 8)
            if model_soft:
                page["soft"] = model_soft
            done += 1
    return done


def save_package(package: dict, data_root: Path) -> Path:
    out = data_root / package["id"]
    out.mkdir(parents=True, exist_ok=True)
    (out / "course_package.json").write_text(json.dumps(package, ensure_ascii=False, indent=1), encoding="utf-8")
    return out
