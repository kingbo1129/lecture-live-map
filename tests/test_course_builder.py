"""上传课件生成课程包：用程序造一份 PPT 式的 PDF 和一份带标题的 Word，看章节、关键词、术语表对不对。"""
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import course_builder as cb  # noqa: E402


def make_pdf(path: Path, fontfile: str | None = None) -> None:
    """12 页：封面、两页介绍、三个中英文章节页，每节后面两页内容。
    默认用 PyMuPDF 自带的中文字体（不嵌入字体文件）；给了 fontfile 就把这份字体嵌进去，和 PowerPoint、Word 导出的 PDF 一样。"""
    import pymupdf

    doc = pymupdf.open()
    pages = [
        ("CDS999: 测试课程 测试讲义", ["第1讲 – 测试"]),
        ("课程安排", ["出勤 30%", "作业 70%", "每周一次"]),
        ("算法地图", ["监督学习", "无监督学习"]),
        ("KNN: K-Nearest Neighbors K 近邻", ["Photo by: someone"]),
        ("K 近邻的基本思想", ["看离新样本最近的 k 个邻居", "邻居里哪一类多就分到哪一类", "k 取奇数避免平票"]),
        ("选择 k 值", ["k 太小容易过拟合", "k 太大欠拟合", "用交叉验证（cross validation）选 k"]),
        ("SVM: Support Vector Machine 支持向量机", ["Photo by: someone"]),
        ("超平面与间隔", ["支持向量机（SVM）找间隔最大的超平面", "间隔越大泛化越好"]),
        ("核函数 kernel", ["线性不可分时映射到高维", "常用核函数有多项式核和径向基核"]),
        ("ANN: Artificial Neural Network 人工神经网络", ["Photo by: someone"]),
        ("感知机", ["感知机是线性的", "多层才能拟合异或"]),
        ("小结", ["回顾 k 近邻、支持向量机和人工神经网络"]),
    ]
    for title, lines in pages:
        page = doc.new_page()
        font = {"fontname": "china-s"} if not fontfile else {"fontname": "embed", "fontfile": fontfile}
        page.insert_text((72, 72), title, fontsize=30, **font)
        for i, line in enumerate(lines):
            page.insert_text((72, 140 + i * 24), line, fontsize=14, **font)
    # PowerPoint 导出的 PDF：每一页一个书签
    doc.set_toc([[1, f"幻灯片 {i}: {t}", i] for i, (t, _) in enumerate(pages, start=1)])
    doc.save(path)
    doc.close()


def make_docx(path: Path) -> None:
    W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    def p(text, bold=False, size=28):
        rpr = f"<w:rPr><w:b/>{'<w:sz w:val=\"%d\"/>' % size if bold else ''}</w:rPr>" if bold else "<w:rPr></w:rPr>"
        return f'<w:p><w:r>{rpr}<w:t xml:space="preserve">{text}</w:t></w:r></w:p>'
    body = (p("速查手册", True, 36) + p("一、说明", True, 32) + p("这份手册讲监督学习里的近邻算法和决策树（decision tree）。") * 3
            + p("二、近邻算法", True, 32) + p("2.1 k 近邻", True) + p("k 近邻（KNN）按邻居投票。它不需要训练，只要记住训练数据。")
            + p("2.2 决策树", True) + p("决策树用判断条件一层层分支。"))
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        z.writestr("word/document.xml", f'<?xml version="1.0"?><w:document xmlns:w="{W}"><w:body>{body}</w:body></w:document>')


def test_pdf():
    with tempfile.TemporaryDirectory() as d:
        src = Path(d) / "lec.pdf"
        make_pdf(src)
        deck = cb.extract(src)
        assert deck.title.startswith("CDS999"), deck.title  # 文档元数据没有标题时用封面
        assert deck.toc == [] and deck.pages[5].title == "选择 k 值", (deck.toc, deck.pages[5].title)
        pkg, warns = cb.build_package(deck, "lec.pdf")
        assert not warns, warns
        tops = [n["title"] for n in pkg["outline"]]
        assert tops[0] == "课程概览" and tops[1].startswith("KNN: K-Nearest Neighbo") and tops[2].startswith("SVM: Support Vector") \
            and tops[3].startswith("ANN: Artificial Neural"), tops
        pre = pkg["outline"][0]
        assert pre["pages"] == [2, 3] and [c["title"] for c in pre["children"]] == ["课程安排", "算法地图"], pre
        knn = pkg["outline"][1]
        assert [c["pages"][0] for c in knn["children"]] == [5, 6] and knn["pages"] == [4, 6], knn
        assert pkg["slide_count"] == 12 and len(pkg["pages"]) == 12
        page6 = next(p for p in pkg["pages"] if p["n"] == 6)
        assert "交叉验证" in page6["keywords"] or "过拟合" in page6["keywords"], page6
        zh_en = {t["en"]: t["zh"] for t in pkg["glossary"]}
        assert zh_en.get("SVM") == "支持向量机", pkg["glossary"]
        ids = [n["id"] for n in pkg["outline"]] + [c["id"] for n in pkg["outline"] for c in n["children"]]
        assert len(ids) == len(set(ids)) and all(len(i) <= 16 for i in ids), ids


def test_docx():
    with tempfile.TemporaryDirectory() as d:
        src = Path(d) / "book.docx"
        make_docx(src)
        deck = cb.extract(src)
        assert [(lvl, name) for lvl, name, _ in deck.toc] == [(1, "一、说明"), (1, "二、近邻算法"), (2, "2.1 k 近邻"), (2, "2.2 决策树")], deck.toc
        pkg, _ = cb.build_package(deck, "book.docx")
        tops = [n["title"] for n in pkg["outline"]]
        assert tops == ["一、说明", "二、近邻算法"], tops
        assert [c["title"] for c in pkg["outline"][1]["children"]] == ["2.1 k 近邻", "2.2 决策树"], pkg["outline"][1]
        assert any(t["en"] == "KNN" and "近邻" in t["zh"] for t in pkg["glossary"]), pkg["glossary"]


def test_bad_file():
    with tempfile.TemporaryDirectory() as d:
        src = Path(d) / "x.ppt"
        src.write_bytes(b"x")
        try:
            cb.extract(src)
            raise AssertionError("旧版 ppt 应该报错")
        except ValueError as exc:
            assert "另存" in str(exc)
