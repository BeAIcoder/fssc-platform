# -*- coding: utf-8 -*-
"""验证：旧10页PDF的空文本页(P5/6/8/9)是否是不同的图片附件。

若这4页渲染出的图像互不相同，则说明它们本应是4个不同附件，
被空文本指纹碰撞的去重逻辑误判为重复而删除。

用法: .venv/Scripts/python.exe dev/verify_empty_pages.py
"""
import hashlib
from pathlib import Path


def main() -> int:
    p = Path(r"D:\Documents\AICode\Trae\zhaodaifei\output\download_payments\示例综合项目\示例商业云南某市项目经办人甲关于接待某商户甲某总一行的接待申请\90000TE0626071000002_业务招待报销单_经办人甲_520.00元.pdf")
    import fitz

    doc = fitz.open(str(p))
    print("=== 旧10页PDF 空文本页(P5/6/8/9) 图像指纹 ===")
    empty_pages = [5, 6, 8, 9]
    sigs = {}
    for i in empty_pages:
        page = doc[i - 1]
        # 渲染缩略图（60dpi 足够区分）
        pix = page.get_pixmap(dpi=60, colorspace=fitz.csRGB)
        data = pix.tobytes("png")
        h = hashlib.md5(data).hexdigest()[:10]
        sigs[i] = h
        # 也看图像对象数量
        imgs = page.get_images(full=True)
        print(f"P{i}: 图像指纹={h}  内嵌图像数={len(imgs)}  尺寸={pix.width}x{pix.height}")

    doc.close()

    unique = set(sigs.values())
    print()
    print(f"4个空页的图像指纹: {sigs}")
    print(f"唯一指纹数: {len(unique)}")
    if len(unique) == 1:
        print("-> 4页图像完全相同（可能确实是重复页）")
    elif len(unique) >= 2:
        print("-> 4页是不同的图像附件！空文本指纹碰撞把它们误删了（根因确认）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
