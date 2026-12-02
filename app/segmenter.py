"""把课堂转写切成句子。

实时模式和回放模式共用：大脑每次拿到的是若干个完整句子。
"""
import re

_SENT_END = re.compile(r"(?<=[。！？!?])")
_CLAUSE_END = re.compile(r"(?<=[，,；;：:])")

LONG_SENTENCE = 75   # 超过这个长度的句子再按逗号切
CLAUSE_MIN = 30      # 按逗号切时，每片至少攒够这么长
TAIL_MIN = 12        # 结尾太短的碎片并回上一片


def split_sentences(text: str) -> list[str]:
    """返回去掉首尾空白的句子列表，标点保留在句尾。"""
    out: list[str] = []
    for raw in _SENT_END.split(text):
        raw = raw.strip()
        if not raw:
            continue
        if len(raw) <= LONG_SENTENCE:
            out.append(raw)
            continue
        buf = ""
        for clause in _CLAUSE_END.split(raw):
            buf += clause
            if len(buf) >= CLAUSE_MIN:
                out.append(buf.strip())
                buf = ""
        if buf.strip():
            out.append(buf.strip())
    return _merge_tails(out)


def _merge_tails(sents: list[str]) -> list[str]:
    merged: list[str] = []
    for s in sents:
        if merged and len(s) < TAIL_MIN:
            merged[-1] += s
        else:
            merged.append(s)
    return merged


def find_sentence_index(sents: list[str], needle: str) -> int:
    """返回第一句包含 needle 的句子下标，找不到时抛 ValueError。"""
    for i, s in enumerate(sents):
        if needle in s:
            return i
    raise ValueError(f"未找到包含「{needle}」的句子")
