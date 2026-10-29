"""临时验证：用生产同款页指纹口径，统计现有 48 个合并 PDF 中可被去掉的重复页。

口径与 download_payments._page_fingerprint_sequence 一致：
文本页取清洗文本 SHA-256；无文本但有图片的页取 72dpi 灰度渲染 SHA-256；空白页跳过。
只读，不改文件。
"""
import hashlib
import sys
import time
from pathlib import Path

import fitz

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from download_payments import _WATERMARK_RE  # noqa: E402

# 仅供分析项目内产出物：拒绝项目目录外的路径，避免被当作任意文件读取入口
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def resolve_inside_project(raw: str) -> Path:
    """把命令行参数解析为项目目录内的路径，越界直接退出。"""
    target = Path(raw).resolve()
    if target != PROJECT_ROOT and PROJECT_ROOT not in target.parents:
        raise SystemExit(f"仅允许分析项目目录内的文件: {target}")
    return target


def page_fp(page: "fitz.Page") -> str | None:
    text = page.get_text().strip()
    if text:
        cleaned = "\n".join(
            ln for ln in text.splitlines() if not _WATERMARK_RE.search(ln)
        ).strip()
        if cleaned:
            return "T" + hashlib.sha256(cleaned.encode("utf-8", "ignore")).hexdigest()
    if not page.get_images(full=True):
        return None
    pix = page.get_pixmap(dpi=72, colorspace=fitz.csGRAY, alpha=False)
    data = pix.samples
    if not data or max(data) - min(data) < 8:
        return None
    return "R" + hashlib.sha256(f"{pix.width}x{pix.height}|".encode() + data).hexdigest()


def main(root: Path) -> None:
    files = sorted(root.rglob("*.pdf"))
    t0 = time.time()
    total_pages = total_dupes = 0
    slowest = (0.0, "")
    for pdf in files:
        t_file = time.time()
        doc = fitz.open(pdf)
        seen: dict[str, int] = {}
        dupes = []
        for idx, page in enumerate(doc, start=1):
            total_pages += 1
            fp = page_fp(page)
            if fp is None:
                continue
            if fp in seen:
                dupes.append((seen[fp], idx))
            else:
                seen[fp] = idx
        doc.close()
        total_dupes += len(dupes)
        elapsed = time.time() - t_file
        if elapsed > slowest[0]:
            slowest = (elapsed, f"{pdf.name} ({len(fitz.open(pdf))}页)")
        if dupes:
            pairs = ", ".join(f"p{a}=p{b}" for a, b in dupes)
            print(f"重复 {len(dupes)} 处  {pdf.relative_to(root).as_posix()}  [{pairs}]")
    print(f"\n文件 {len(files)} 个 / 页 {total_pages} / 可去重页 {total_dupes}")
    print(f"耗时 {time.time()-t0:.1f}s，最慢单文件 {slowest[0]:.1f}s {slowest[1]}")


if __name__ == "__main__":
    main(resolve_inside_project(sys.argv[1]))
