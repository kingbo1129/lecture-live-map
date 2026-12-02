"""课件定位：内容匹配优先；匹配不上时按老师所在章节推断，且标明是推断。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.slide_locator import SlideLocator  # noqa: E402

PAGES = {
    10: {"keywords": ["树干", "树冠", "近似"], "soft": ["准确率", "经验"]},
    11: {"keywords": ["训练阶段", "测试阶段", "参数", "最优解"], "soft": ["训练", "流程", "标签"]},
    12: {"keywords": ["风险评估", "垃圾邮件", "肿瘤"], "soft": ["保险", "邮件", "年龄"]},
    13: {"keywords": ["朴素贝叶斯", "决策树", "规则学习"], "soft": ["规则", "分类方法"]},
    19: {"keywords": ["k 值"], "soft": []},
    20: {"keywords": ["优点", "缺点"], "soft": []},
}


def test_content_match_wins():
    loc = SlideLocator(PAGES)
    m = loc.locate("我们先看训练阶段，再看测试阶段，参数怎么选")
    assert m and m.page == 11 and m.source == "content", m


def test_sticky_inside_section():
    loc = SlideLocator(PAGES)
    m = loc.locate("然后讲一个例子", prev=12, hint_pages=[11, 12])
    assert m and m.page == 12 and m.source == "inferred" and m.hits == (), m


def test_infer_by_keywords_within_section():
    loc = SlideLocator(PAGES)
    m = loc.locate("这个流程里训练的时候要注意标签", hint_pages=[11, 12])
    assert m and m.page == 11 and m.source == "inferred" and set(m.hits) == {"训练", "流程", "标签"}, m
    # 单个 soft 词不够
    assert loc.locate("讲讲训练", hint_pages=[11, 12]) is None
    # 命中的页（11）不在该章节范围内：不被它带跑；只有两页的章节没线索就取第一页
    m = loc.locate("这个流程里训练的时候要注意标签", hint_pages=[12, 13])
    assert m and m.page == 12 and m.source == "inferred" and m.hits == (), m


def test_infer_narrow_section_without_hits():
    loc = SlideLocator(PAGES)
    m = loc.locate("随便说点什么", hint_pages=[19, 20])
    assert m and m.page == 19 and m.source == "inferred", m
    # 范围宽又没线索：宁可不显示
    assert loc.locate("随便说点什么", hint_pages=[19, 23]) is None
    assert loc.locate("随便说点什么", hint_pages=None) is None
    assert loc.locate("随便说点什么", hint_pages=[19]) is None


def test_strong_hit_outside_hint_still_content_matched():
    loc = SlideLocator(PAGES)
    m = loc.locate("朴素贝叶斯和决策树和规则学习", hint_pages=[11, 12])
    assert m and m.page == 13 and m.source == "content", m
