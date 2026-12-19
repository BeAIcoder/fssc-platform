"""验证切片不再混入相邻回单内容 - dev/verify_slice_clean.py

对**每一个**回单切片（不只已匹配的）重新裁切，校验：
  1. 切片文本中的每一行，都能在「本回单区域内」的文本行里找到
     （区域外独有的文本不得出现——即不混入相邻回单）
  2. 下一张回单的抬头关键词（标题/凭证字样）只出现一次
"""
from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import fitz  # noqa: E402

from receipt_matcher import slice_receipts  # noqa: E402

RECEIPTS = Path(r"D:/Desktop/1 (2)")

# 回单抬头关键词（各银行通用）
HEAD_MARKS = ("收付款业务回单", "回单凭证", "国内支付业务", "单位客户专用回单",
              "收费回单", "付款业务回单", "电子回单")


def _page_lines(page):
    """返回 [(center_y, text)]，文本已去空白。"""
    out = []
    try:
        d = page.get_text("dict")
    except Exception:
        return out
    for blk in d.get("blocks", []):
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines", []):
            bbox = ln.get("bbox")
            if not bbox:
                continue
            txt = "".join(sp["text"] for sp in ln["spans"]).strip()
            if txt:
                out.append(((bbox[1] + bbox[3]) / 2, txt))
    return out


def main() -> int:
    triples = slice_receipts(sorted(RECEIPTS.glob("*.pdf")))
    print(f"待校验切片: {len(triples)} 个\n")

    bad = []
    tmp = Path(tempfile.mkdtemp(prefix="slicecheck_"))
    try:
        for idx, (src, s, cutter) in enumerate(triples):
            out = tmp / f"s{idx}.pdf"
            try:
                cutter.cut_and_save(s, str(out))
            except Exception as e:
                bad.append((src, s, f"裁切异常: {e}", []))
                continue
            if not out.exists():
                bad.append((src, s, "未生成文件", []))
                continue

            doc = fitz.open(str(src))
            try:
                page = doc[s.page_idx]
                lines = _page_lines(page)
            finally:
                doc.close()
            inside = {t for c, t in lines if s.y_top - 1 <= c <= s.y_bottom + 1}
            # 区域内文本的多重集合（用于标题次数核对）
            inside_multi = [t for c, t in lines
                            if s.y_top - 1 <= c <= s.y_bottom + 1]

            cut = fitz.open(str(out))
            try:
                text = "\n".join(cut[i].get_text() for i in range(cut.page_count))
            finally:
                cut.close()
            cut_lines = [l.strip() for l in text.splitlines() if l.strip()]

            # 1) 区域外独有文本混入
            foreign = [t for t in cut_lines
                       if len(t) > 6 and t not in inside]
            # 2) 抬头关键词次数（应等于区域内出现次数）
            head_extra = []
            for mark in HEAD_MARKS:
                n_cut = text.count(mark)
                n_in = sum(1 for t in inside_multi if mark in t)
                if n_cut > n_in:
                    head_extra.append(f"{mark}: 切片{n_cut}次/区域{n_in}次")
            if foreign or head_extra:
                bad.append((src, s, "foreign", foreign[:3] + head_extra))
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)

    if bad:
        print(f"❌ 有残留的切片: {len(bad)}/{len(triples)}")
        for src, s, why, detail in bad[:10]:
            print(f"  {Path(src).name} P{s.page_idx + 1} "
                  f"y={s.y_top:.0f}-{s.y_bottom:.0f} 金额={s.amount:,.2f}")
            for d in detail:
                print(f"      {d}")
    else:
        print(f"✅ 全部 {len(triples)} 个切片只含本回单内容，无相邻回单残留")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
