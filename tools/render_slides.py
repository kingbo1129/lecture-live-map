"""把课件 PDF 的每一页渲染成图片，供页面显示"课件当前页"缩略图。

这是课前准备步骤，运行时不需要这个依赖。用法：
    .venv/bin/python tools/render_slides.py <pdf> <输出目录>
"""
import sys
from pathlib import Path

import pymupdf as fitz  # PyMuPDF


def main(pdf_path: str, out_dir: str, width: int = 1100) -> None:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    doc = fitz.open(pdf_path)
    for i, page in enumerate(doc, start=1):
        zoom = width / page.rect.width
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        pix.save(out / f"p{i:02d}.png")
    print(f"rendered {len(doc)} pages -> {out}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 1100)
