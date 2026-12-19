# -*- coding: utf-8 -*-
"""对比新旧 download_payments 目录：每个标题下的 PDF 文件差异。

用法: .venv/Scripts/python.exe dev/compare_download_payments.py
"""
import os
from pathlib import Path

OLD = Path(r"D:\Documents\AICode\Trae\zhaodaifei\output\download_payments")
NEW = Path(r"D:\资产库\01-财税自动化\FSSC财务自动化平台\dist\付款单下载工具\output\download_payments")


def walk_files(root: Path) -> dict[str, dict[str, int]]:
    """返回 {相对目录: {文件名: 大小}}。"""
    result: dict[str, dict[str, int]] = {}
    for dirpath, _dirnames, filenames in os.walk(root):
        if not filenames:
            continue
        rel = Path(dirpath).relative_to(root)
        result[str(rel)] = {f: os.path.getsize(os.path.join(dirpath, f)) for f in filenames}
    return result


def main() -> int:
    old = walk_files(OLD)
    new = walk_files(NEW)

    old_total = sum(len(v) for v in old.values())
    new_total = sum(len(v) for v in new.values())
    print(f"=== 原项目 PDF 总数: {old_total} / 新项目: {new_total} ===\n")

    old_titles = {k: v for k, v in old.items() if len(Path(k).parts) >= 2}
    new_titles = {k: v for k, v in new.items() if len(Path(k).parts) >= 2}

    print("【每个标题下 PDF 数量对比】")
    print(f"{'标题':<70} {'旧数':>4} {'新数':>4} {'差异':>5}")
    diffs = 0
    for title in sorted(set(old_titles) | set(new_titles)):
        oc = len(old_titles.get(title, {}))
        nc = len(new_titles.get(title, {}))
        if nc != oc:
            diffs += 1
            mark = "  <- 少了" if nc < oc else "  <- 多了"
            print(f"{title[:68]:<70} {oc:>4} {nc:>4} {nc - oc:>+5}{mark}")

    if not diffs:
        print("（各标题 PDF 数量一致）")

    print("\n【具体缺失的 PDF 文件】")
    found = 0
    for title in sorted(set(old_titles) & set(new_titles)):
        for f in old_titles[title]:
            if f not in new_titles[title]:
                found += 1
                print(f"  缺失: {title} / {f}")
    if not found:
        print("（无缺失文件，仅数量一致但可能内容/页数不同，需进一步查 PDF 页数）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
