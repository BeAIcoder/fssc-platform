"""
银行回单智能切分工具 - GUI版本
==============================
从多笔回单PDF中精准提取匹配金额的单笔回单的图形界面。

引擎核心: receipt_cutter.ReceiptCutter / receipt_cutter.ReceiptSlice

定位说明（2026-07-17 阶段 3 审计）：
  本脚本是 tkinter 桌面 GUI 入口，面向终端用户手动操作，不被代码 import（正常状态）。
  与命令行管线（run_platform.py → match_and_verify.py）并行存在，服务不同场景：
    - GUI：人工逐张核对、可视化预览、交互式切分
    - 命令行：批量自动化、无人值守
  保留于根目录。内核 receipt_cutter 被双方复用（DRY）。
"""

import os
import re
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext
from typing import List, Optional

# 共享引擎 - 复用 receipt_cutter 的核心逻辑，消除重复代码
from receipt_cutter import ReceiptCutter, ReceiptSlice
from config import AMOUNT_TOLERANCE


# ───────────────────────────── GUI 界面 ─────────────────────────────

class ReceiptExtractorGUI:
    """银行回单智能切分 GUI — 基于 tkinter 的桌面工具。

    提供文件/文件夹选择、金额输入、回单列表浏览（Treeview）、
    详情展示、预览图生成、单笔保存和批量保存等功能。
    底层引擎复用 receipt_cutter.ReceiptCutter。
    """

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("🏦 银行回单智能切分工具")
        self.root.geometry("1100x800")
        self.root.minsize(900, 700)

        self.current_pdf: Optional[str] = None
        self.extractor: Optional[ReceiptCutter] = None
        self.receipts: List[ReceiptSlice] = []

        self._build_ui()

    def _build_ui(self):
        # ===== 顶部工具栏 =====
        toolbar = ttk.Frame(self.root, padding=5)
        toolbar.pack(fill=tk.X)

        ttk.Button(toolbar, text="📂 选择PDF文件", command=self._select_pdf).pack(side=tk.LEFT, padx=5)
        ttk.Button(toolbar, text="📂 选择PDF文件夹", command=self._select_folder).pack(side=tk.LEFT, padx=5)
        ttk.Separator(toolbar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=10)

        ttk.Label(toolbar, text="目标金额（用,分隔）:").pack(side=tk.LEFT, padx=5)
        self.amount_var = tk.StringVar()
        ttk.Entry(toolbar, textvariable=self.amount_var, width=40).pack(side=tk.LEFT, padx=5)

        ttk.Button(toolbar, text="🔍 解析并匹配", command=self._parse_and_match).pack(side=tk.LEFT, padx=10)
        ttk.Button(toolbar, text="💾 保存匹配结果", command=self._save_matches).pack(side=tk.LEFT, padx=5)

        # ===== 主内容区分割 =====
        paned = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        # -- 左侧：回单列表 --
        left_frame = ttk.LabelFrame(paned, text="📋 识别到的回单列表", padding=5)
        paned.add(left_frame, weight=1)

        # 筛选/搜索框
        filter_frame = ttk.Frame(left_frame)
        filter_frame.pack(fill=tk.X, pady=(0, 5))
        ttk.Label(filter_frame, text="筛选:").pack(side=tk.LEFT)
        self.filter_var = tk.StringVar()
        ttk.Entry(filter_frame, textvariable=self.filter_var, width=20).pack(side=tk.LEFT, padx=5)
        ttk.Button(filter_frame, text="🔍", command=self._apply_filter, width=3).pack(side=tk.LEFT)

        # Treeview
        cols = ("index", "page", "title", "date", "amount", "payer", "payee", "remark")
        self.tree = ttk.Treeview(left_frame, columns=cols, show="headings", height=20)
        self.tree.heading("index", text="#")
        self.tree.heading("page", text="页")
        self.tree.heading("title", text="回单类型")
        self.tree.heading("date", text="日期")
        self.tree.heading("amount", text="金额")
        self.tree.heading("payer", text="付款人")
        self.tree.heading("payee", text="收款人")
        self.tree.heading("remark", text="备注")

        self.tree.column("index", width=30, anchor=tk.CENTER)
        self.tree.column("page", width=30, anchor=tk.CENTER)
        self.tree.column("title", width=100)
        self.tree.column("date", width=80)
        self.tree.column("amount", width=80, anchor=tk.E)
        self.tree.column("payer", width=120)
        self.tree.column("payee", width=120)
        self.tree.column("remark", width=150)

        vsb = ttk.Scrollbar(left_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", self._on_double_click)

        # -- 右侧：详情与预览 --
        right_frame = ttk.LabelFrame(paned, text="🔍 回单详情", padding=5)
        paned.add(right_frame, weight=1)

        # 详情文本
        self.detail_text = scrolledtext.ScrolledText(right_frame, wrap=tk.WORD, height=15, font=("Consolas", 10))
        self.detail_text.pack(fill=tk.BOTH, expand=True, pady=5)

        # 预览图区域
        self.preview_label = ttk.Label(right_frame, text="[选择回单查看预览]", anchor=tk.CENTER)
        self.preview_label.pack(fill=tk.BOTH, expand=True, pady=5)

        # 操作按钮
        btn_frame = ttk.Frame(right_frame)
        btn_frame.pack(fill=tk.X, pady=5)
        ttk.Button(btn_frame, text="🖼️ 预览选中项", command=self._preview_selected).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="💾 保存选中项", command=self._save_selected).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="📁 打开输出目录", command=self._open_output_dir).pack(side=tk.LEFT, padx=5)

        # ===== 底部状态栏 =====
        self.status_var = tk.StringVar(value="就绪")
        status = ttk.Label(self.root, textvariable=self.status_var, relief=tk.SUNKEN, anchor=tk.W)
        status.pack(fill=tk.X, side=tk.BOTTOM)

    # ── 事件处理 ──

    def _select_pdf(self):
        path = filedialog.askopenfilename(
            title="选择银行回单PDF",
            filetypes=[("PDF文件", "*.pdf"), ("所有文件", "*.*")]
        )
        if path:
            self.current_pdf = path
            self.status_var.set(f"已选择: {os.path.basename(path)}")

    def _select_folder(self):
        folder = filedialog.askdirectory(title="选择包含PDF的文件夹")
        if folder:
            self.current_pdf = folder
            self.status_var.set(f"已选择文件夹: {folder}")

    def _parse_and_match(self):
        if not self.current_pdf:
            messagebox.showwarning("提示", "请先选择PDF文件或文件夹")
            return

        paths = []
        if os.path.isfile(self.current_pdf) and self.current_pdf.lower().endswith('.pdf'):
            paths = [self.current_pdf]
        elif os.path.isdir(self.current_pdf):
            for root, _, files in os.walk(self.current_pdf):
                for f in files:
                    if f.lower().endswith('.pdf'):
                        paths.append(os.path.join(root, f))

        if not paths:
            messagebox.showwarning("提示", "未找到PDF文件")
            return

        # 解析目标金额
        target_amounts = self._parse_amounts(self.amount_var.get())

        self.receipts.clear()
        all_items = []
        for path in paths:
            try:
                cutter = ReceiptCutter(path)
                items = cutter.extract_all()
                for item in items:
                    item._source_pdf = path  # 附加源文件路径
                all_items.extend(items)
                cutter.close()
            except Exception as e:
                self.status_var.set(f"⚠️ {os.path.basename(path)} 解析失败: {e}")

        self.receipts = all_items
        self._populate_tree()

        # 如果有目标金额，高亮匹配项
        if target_amounts:
            matched = 0
            for item in self.receipts:
                for amt in target_amounts:
                    if abs(item.amount - amt) <= AMOUNT_TOLERANCE:
                        item._matched = True
                        matched += 1
                        break
                else:
                    item._matched = False
            self._populate_tree(highlight_matches=True)
            self.status_var.set(f"共解析 {len(self.receipts)} 笔回单，匹配到 {matched} 笔 (目标金额: {target_amounts})")
        else:
            self.status_var.set(f"共解析 {len(self.receipts)} 笔回单")

    def _parse_amounts(self, text: str) -> List[float]:
        """解析用户输入的金额字符串"""
        amounts = []
        for part in re.split(r'[,，;；\s]+', text.strip()):
            if not part:
                continue
            # 支持各种格式：780, 780.00, 780.0, 780,00 (欧元), 1,234.56
            clean = part.replace(',', '').replace('，', '').strip()
            try:
                amounts.append(float(clean))
            except ValueError:
                continue
        return amounts

    def _populate_tree(self, highlight_matches: bool = False):
        self.tree.delete(*self.tree.get_children())
        for i, r in enumerate(self.receipts, 1):
            values = (i, r.page_idx + 1, r.title, r.date,
                      f"{r.amount:,.2f}" if r.amount else "-",
                      r.payer, r.payee, r.remark)

            if highlight_matches and hasattr(r, '_matched') and r._matched:
                self.tree.insert("", tk.END, values=values, tags=("matched",))
            else:
                self.tree.insert("", tk.END, values=values)

        if highlight_matches:
            self.tree.tag_configure("matched", background="#90EE90")

    def _apply_filter(self):
        keyword = self.filter_var.get().strip()
        if not keyword:
            self._populate_tree()
            return

        self.tree.delete(*self.tree.get_children())
        for i, r in enumerate(self.receipts, 1):
            search_text = f"{r.title} {r.date} {r.amount} {r.payer} {r.payee} {r.remark} {r.full_text}"
            if keyword.lower() in search_text.lower():
                values = (i, r.page_idx + 1, r.title, r.date,
                          f"{r.amount:,.2f}" if r.amount else "-",
                          r.payer, r.payee, r.remark)
                self.tree.insert("", tk.END, values=values)

    def _on_select(self, event):
        sel = self.tree.selection()
        if not sel:
            return
        item = self.tree.item(sel[0])
        idx = int(item["values"][0]) - 1
        if 0 <= idx < len(self.receipts):
            r = self.receipts[idx]
            self._show_detail(r)

    def _on_double_click(self, event):
        self._preview_selected()

    def _show_detail(self, r: ReceiptSlice):
        self.detail_text.delete(1.0, tk.END)
        info = f"""【回单 #{self.receipts.index(r) + 1}】
───────────────────────
回单类型: {r.title}
银行类型: {r.bank_type}
记账日期: {r.date}
回单号:   {r.receipt_no}

💰 金额信息
  小写金额: {r.amount:,.2f} 元
  原始文本: {r.amount_raw}

👤 往来信息
  付款人: {r.payer}
  收款人: {r.payee}

📝 备注: {r.remark}

📐 页面位置
  页码: {r.page_idx + 1}
  Y坐标: {r.y_top:.1f} - {r.y_bottom:.1f}

📄 完整文本:
{r.text[:800]}
"""
        self.detail_text.insert(tk.END, info)

    def _preview_selected(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showwarning("提示", "请先选中一行")
            return
        item = self.tree.item(sel[0])
        idx = int(item["values"][0]) - 1
        if not (0 <= idx < len(self.receipts)):
            return

        r = self.receipts[idx]
        # 确保有源PDF路径
        pdf_path = getattr(r, '_source_pdf', self.current_pdf)
        if not pdf_path or not os.path.isfile(pdf_path):
            messagebox.showerror("错误", "无法找到源PDF文件")
            return

        try:
            cutter = ReceiptCutter(pdf_path)
            # 重新提取确保坐标正确
            all_items = cutter.extract_all()
            if idx < len(all_items):
                r = all_items[idx]
            else:
                r = all_items[0] if all_items else None

            if r is None:
                messagebox.showerror("错误", "无法生成预览")
                return

            tmp_png = os.path.join(os.path.dirname(pdf_path), f"_preview_{idx}.png")
            cutter.preview(r, tmp_png, zoom=2.0)
            cutter.close()

            # 显示图片
            from PIL import Image, ImageTk
            img = Image.open(tmp_png)
            # 缩放适应窗口
            max_w, max_h = 500, 600
            img.thumbnail((max_w, max_h))
            photo = ImageTk.PhotoImage(img)

            self.preview_label.configure(image=photo, text="")
            self.preview_label.image = photo  # 保持引用

            self.status_var.set(f"预览已生成: {os.path.basename(tmp_png)}")
        except Exception as e:
            messagebox.showerror("预览失败", str(e))
            self.status_var.set(f"预览失败: {e}")

    def _save_selected(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showwarning("提示", "请先选中一行")
            return

        item = self.tree.item(sel[0])
        idx = int(item["values"][0]) - 1
        if not (0 <= idx < len(self.receipts)):
            return

        r = self.receipts[idx]
        pdf_path = getattr(r, '_source_pdf', self.current_pdf)
        if not pdf_path or not os.path.isfile(pdf_path):
            messagebox.showerror("错误", "无法找到源PDF文件")
            return

        # 选择保存路径
        default_name = r.to_filename()
        out_path = filedialog.asksaveasfilename(
            title="保存回单PDF",
            initialfile=default_name,
            defaultextension=".pdf",
            filetypes=[("PDF文件", "*.pdf")]
        )
        if not out_path:
            return

        try:
            cutter = ReceiptCutter(pdf_path)
            all_items = cutter.extract_all()
            if idx < len(all_items):
                r = all_items[idx]
            cutter.cut_and_save(r, out_path)
            cutter.close()
            self.status_var.set(f"✅ 已保存: {os.path.basename(out_path)}")
            messagebox.showinfo("成功", f"回单已保存到:\n{out_path}")
        except Exception as e:
            messagebox.showerror("保存失败", str(e))

    def _save_matches(self):
        """批量保存匹配目标金额的回单"""
        target_amounts = self._parse_amounts(self.amount_var.get())
        if not target_amounts:
            messagebox.showwarning("提示", "请先输入目标金额")
            return
        if not self.receipts:
            messagebox.showwarning("提示", "请先解析回单")
            return

        out_dir = filedialog.askdirectory(title="选择保存目录")
        if not out_dir:
            return

        saved = 0
        skipped = 0
        for r in self.receipts:
            matched = False
            for amt in target_amounts:
                if abs(r.amount - amt) <= AMOUNT_TOLERANCE:
                    matched = True
                    break
            if not matched:
                skipped += 1
                continue

            pdf_path = getattr(r, '_source_pdf', self.current_pdf)
            if not pdf_path or not os.path.isfile(pdf_path):
                skipped += 1
                continue

            try:
                cutter = ReceiptCutter(pdf_path)
                # 重新定位
                all_items = cutter.extract_all()
                found = None
                for item in all_items:
                    if abs(item.amount - r.amount) <= AMOUNT_TOLERANCE and item.receipt_no == r.receipt_no:
                        found = item
                        break
                if not found:
                    found = all_items[0] if all_items else None

                if found:
                    out_name = found.to_filename()
                    out_path = os.path.join(out_dir, out_name)
                    # 避免覆盖
                    counter = 1
                    base, extn = os.path.splitext(out_path)
                    while os.path.exists(out_path):
                        out_path = f"{base}_{counter}{extn}"
                        counter += 1

                    cutter.cut_and_save(found, out_path)
                    saved += 1
                cutter.close()
            except Exception as e:
                self.status_var.set(f"⚠️ 保存失败 ({r.receipt_no}): {e}")
                skipped += 1

        self.status_var.set(f"✅ 保存 {saved} 笔，跳过 {skipped} 笔")
        messagebox.showinfo("完成", f"匹配的回单已保存!\n成功: {saved} 笔\n跳过: {skipped} 笔")

    def _open_output_dir(self):
        import subprocess
        out_dir = os.path.dirname(self.current_pdf) if self.current_pdf else os.getcwd()
        if os.name == 'nt':
            os.startfile(out_dir)
        else:
            subprocess.run(["open", out_dir], check=False)


# ───────────────────────────── 命令行入口 ─────────────────────────────

def main():
    """主入口"""
    import argparse
    parser = argparse.ArgumentParser(description="银行回单智能切分工具")
    parser.add_argument("--pdf", "-p", help="输入PDF文件路径")
    parser.add_argument("--amount", "-a", help="目标金额（支持多值，逗号分隔）")
    parser.add_argument("--output", "-o", help="输出目录")
    parser.add_argument("--gui", "-g", action="store_true", help="启动GUI界面")
    args = parser.parse_args()

    if args.gui or (not args.pdf and not args.amount):
        # 启动GUI
        root = tk.Tk()
        ReceiptExtractorGUI(root)  # 创建GUI实例，由root.mainloop()持有引用
        root.mainloop()
        return

    # 命令行模式
    if not args.pdf:
        print("错误: 请指定PDF文件路径 (--pdf)")
        return

    target_amounts = []
    if args.amount:
        for part in re.split(r'[,，;；\s]+', args.amount.strip()):
            try:
                target_amounts.append(float(part.replace(',', '')))
            except ValueError:
                continue

    cutter = ReceiptCutter(args.pdf)
    receipts = cutter.extract_all()
    print(f"共识别 {len(receipts)} 笔回单:")
    for i, r in enumerate(receipts, 1):
        print(f"  {i}. [{r.title}] {r.date} ¥{r.amount:,.2f} | 付:{r.payer} → 收:{r.payee} | {r.remark}")

    if target_amounts:
        print(f"\n目标金额: {target_amounts}")
        out_dir = args.output or os.path.dirname(args.pdf)
        os.makedirs(out_dir, exist_ok=True)

        for r in receipts:
            for amt in target_amounts:
                if abs(r.amount - amt) <= AMOUNT_TOLERANCE:
                    out_name = r.to_filename()
                    out_path = os.path.join(out_dir, out_name)
                    counter = 1
                    base, extn = os.path.splitext(out_path)
                    while os.path.exists(out_path):
                        out_path = f"{base}_{counter}{extn}"
                        counter += 1

                    cutter.cut_and_save(r, out_path)
                    print(f"✅ 已保存匹配回单: {out_name} (金额: ¥{r.amount:,.2f})")
                    break

    cutter.close()


if __name__ == "__main__":
    main()
