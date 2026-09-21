# -*- coding: utf-8 -*-
"""渲染 PDF 指定页为 PNG，供人工查看缺失附件内容。

用法: .venv/Scripts/python.exe dev/render_pdf_pages.py <pdf路径> <页码1,页码2,...> <输出目录>
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> int:
    if len(sys.argv) != 4:
        print(__doc__)
        return 1
    pdf_path = Path(sys.argv[1])
    pages = [int(x) for x in sys.argv[2].split(",")]
    out_dir = Path(sys.argv[3])
    out_dir.mkdir(parents=True, exist_ok=True)

    import fitz
    doc = fitz.open(str(pdf_path))
    for p in pages:
        page = doc[p - 1]  # 1-based
        pix = page.get_pixmap(dpi=120)
        out = out_dir / f"page{p:02d}.png"
        pix.save(str(out))
        print(f"已渲染 {out} ({pix.width}x{pix.height})")
    doc.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
