# -*- coding: utf-8 -*-
"""对比新旧 download_payments 同名 PDF 的页数，找出页数变少（附件缺失）的文件。

用法: .venv/Scripts/python.exe dev/compare_pdf_pages.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils.pdf_utils import open_pdf  # noqa: E402 统一打开入口

OLD = Path(r"D:\Documents\AICode\Trae\zhaodaifei\output\download_payments")
NEW = Path(r"D:\资产库\01-财税自动化\FSSC财务自动化平台\dist\付款单下载工具\output\download_payments")


def pdf_pages(path: Path) -> int:
    """返回 PDF 页数（用项目统一 open_pdf，异常返回 -1）。"""
    try:
        with open_pdf(str(path)) as doc:
            return doc.page_count
    except Exception:
        return -1


def main() -> int:
    old_files = sorted(p for p in OLD.rglob("*.pdf") if not p.name.startswith("."))
    new_files = sorted(p for p in NEW.rglob("*.pdf") if not p.name.startswith("."))

    # 用相对路径（标题/文件名）做键
    old_map = {str(p.relative_to(OLD)): p for p in old_files}
    new_map = {str(p.relative_to(NEW)): p for p in new_files}

    print(f"旧 {len(old_map)} 个 PDF / 新 {len(new_map)} 个 PDF\n")
    print("【PDF 页数对比（页数减少 = 附件可能缺失）】")
    print(f"{'相对路径':<60} {'旧页':>4} {'新页':>4} {'差异':>5}")

    reduced = []
    for rel, op in old_map.items():
        np_ = new_map.get(rel)
        if np_ is None:
            print(f"{rel[:58]:<60} 缺失文件")
            continue
        opg, npg = pdf_pages(op), pdf_pages(np_)
        if npg != opg:
            mark = "  <- 页数减少" if npg < opg else ""
            print(f"{rel[:58]:<60} {opg:>4} {npg:>4} {npg - opg:>+5}{mark}")
            if npg < opg:
                reduced.append((rel, opg, npg))

    print("\n=== 页数减少的文件汇总 ===")
    if not reduced:
        print("（无页数减少）")
    for rel, opg, npg in reduced:
        print(f"  {rel} : {opg} -> {npg} 页 (少 {opg - npg} 页)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
