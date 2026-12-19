# -*- coding: utf-8 -*-
"""复现下载记录的去重过程，确认哪些附件被 deduplicate_by_content 误删。

用法: .venv/Scripts/python.exe dev/repro_dedup.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import download_payments as dp  # noqa: E402


def main() -> int:
    # 模拟这条业务招待记录的 files 列表：
    # 申请单审批表 / 报销单审批表 / 各附件
    # 用旧 10 页 PDF 拆页模拟不现实，改为观察 dedup 对含空页文件的判定
    print("=== 观察 _page_fingerprint_sequence 对含空页文件的指纹 ===")
    p = Path(r"D:\Documents\AICode\Trae\zhaodaifei\output\download_payments\示例综合项目\示例商业云南某市项目经办人甲关于接待某商户甲某总一行的接待申请\90000TE0626071000002_业务招待报销单_经办人甲_520.00元.pdf")
    seq = dp._page_fingerprint_sequence(p)
    print(f"旧10页PDF指纹序列: {seq}")

    # 新7页PDF
    p2 = Path(r"D:\资产库\01-财税自动化\FSSC财务自动化平台\dist\付款单下载工具\output\download_payments\示例综合项目\示例商业云南某市项目经办人甲关于接待某商户甲某总一行的接待申请\90000TE0626071000002_业务招待报销单_经办人甲_520.00元.pdf")
    seq2 = dp._page_fingerprint_sequence(p2)
    print(f"新7页PDF指纹序列: {seq2}")

    # 关键：两个 PDF 是否被判定为"相同"？若 seq 和 seq2 相同，说明去重会把一个当另一个的重复
    print()
    print(f"两文件指纹相同? {seq == seq2}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
