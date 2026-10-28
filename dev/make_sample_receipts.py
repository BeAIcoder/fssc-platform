# -*- coding: utf-8 -*-
"""重建 test_match_engine 所需的样例回单 PDF（全掩码合成数据）
==================================================================

背景
----
tests/test_match_engine.py 的 TestCollectPdfs / TestBuildIndex 依赖
``BankReceipt/_tmp_extract/<账号>_<标签>/`` 目录下的回单 PDF：
- collect_all_pdfs 以目录名前缀作为账号分组（match_engine.collect_all_pdfs）
- TestCollectPdfs 断言存在 6217000000000001/002/003 三个账号
- TestBuildIndex 断言存在 ≥2 个 "15000" 开头账号且能解析出回单切片

2026-10-01 起 conftest 将 OUTPUT_DIR 重定向到会话临时目录，真实 output/
下的回单对测试不可见，这两个测试自此一直静默跳过。2026-10-29 修复：
样例固化为入库 fixtures（``tests/fixtures/sample_receipts/``，纯掩码
合成数据），conftest 在隔离模式下复制进会话临时目录，测试恢复实跑。

用法
----
    python dev/make_sample_receipts.py           # 重新生成入库 fixtures 并自校验
    python dev/make_sample_receipts.py --clean   # 仅清空样例目录后重建

产物落在 tests/fixtures/sample_receipts/（合成数据，入库）。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.pdfbase import pdfmetrics  # noqa: E402
from reportlab.pdfbase.cidfonts import UnicodeCIDFont  # noqa: E402
from reportlab.pdfgen import canvas  # noqa: E402

RECEIPT_ROOT = PROJECT / "tests" / "fixtures" / "sample_receipts"

# 账号 → (标签, 金额, 回单编号)。账号与金额均为合成样例，非真实数据。
SAMPLES: dict[str, tuple[str, str, str]] = {
    "6217000000000001": ("样例A", "1,000.00", "SAMPLE2026001"),
    "6217000000000002": ("样例B", "2,000.00", "SAMPLE2026002"),
    "6217000000000003": ("样例C", "3,000.00", "SAMPLE2026003"),
    "15000123456789001": ("样例D", "4,000.00", "SAMPLE2026004"),
    "15000123456789002": ("样例E", "5,000.00", "SAMPLE2026005"),
}

# 平安电子回单版式：一页一单；「借方回单」使其被判定为付款回单；
# 小写/付款人名称/付款人账号/收款人名称/收款人账号/记账日期/回单编号
# 分别命中 receipt_cutter 的 AMOUNT/PAYER/PAYER_ACCOUNT/PAYEE/PAYEE_ACCOUNT/
# DATE/RECEIPT_NO 正则。
RECEIPT_TEXT = """平安银行电子回单
电子回单（转账）
借方回单

回单编号：{receipt_no}
记账日期：2026-10-20
交易日期：2026-10-20

付款人名称：样例付款方{label}有限公司
付款人账号：{account}

收款人名称：样例收款方有限公司
收款人账号：6217999999999999

币别：人民币
金额：CNY{amount}
小写：{amount_plain}

用途：样例货款
备注：本回单为测试合成样例，非真实交易凭证
"""


def build_pdf(path: Path, account: str, label: str, amount: str, receipt_no: str) -> None:
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    path.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(path), pagesize=A4)
    c.setFont("STSong-Light", 11)
    text = RECEIPT_TEXT.format(
        receipt_no=receipt_no,
        label=label,
        account=account,
        amount=amount,
        amount_plain=amount.replace(",", ""),
    )
    y = 780
    for ln in text.splitlines():
        c.drawString(60, y, ln)
        y -= 22
    c.save()


def main() -> int:
    ap = argparse.ArgumentParser(description="重建 test_match_engine 样例回单 PDF（合成数据）")
    ap.add_argument("--clean", action="store_true", help="先清空样例目录再重建")
    args = ap.parse_args()

    if args.clean and RECEIPT_ROOT.exists():
        import shutil
        shutil.rmtree(RECEIPT_ROOT)

    print(f"[样例回单] 输出目录: {RECEIPT_ROOT}")
    for account, (label, amount, receipt_no) in SAMPLES.items():
        pdf_path = RECEIPT_ROOT / f"{account}_{label}" / "样例回单.pdf"
        build_pdf(pdf_path, account, label, amount, receipt_no)
        print(f"  生成 {pdf_path.relative_to(PROJECT)}")

    # 自校验：用项目自身的 ReceiptCutter 重新解析，确保测试夹具可用
    from receipt_cutter import ReceiptCutter

    ok = True
    for account, (label, amount, _no) in SAMPLES.items():
        pdf_path = RECEIPT_ROOT / f"{account}_{label}" / "样例回单.pdf"
        cutter = ReceiptCutter(str(pdf_path))
        slices = cutter.extract_all()
        cutter.close()
        debit = [s for s in slices if s.amount > 0 and not s.is_credit]
        expect = float(amount.replace(",", ""))
        good = any(abs(s.amount - expect) < 0.01 for s in debit)
        state = "OK" if good else "FAIL"
        print(f"  校验 {account}: 切片 {len(slices)} 笔, 借方金额命中 {state}")
        ok = ok and good

    if not ok:
        print("[样例回单] 自校验失败——生成的 PDF 未能被 ReceiptCutter 解析")
        return 1
    print("[样例回单] 全部生成并通过自校验")
    return 0


if __name__ == "__main__":
    sys.exit(main())
