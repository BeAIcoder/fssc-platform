#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
待付池会计付款单下载工具（GUI）

基于 download_payments.py 的泛用桌面小工具：
- 手动输入用户名/密码
- 门户/FSSC 地址默认读取 .env，可在界面中修改
- 选择项目（4 个云南项目，可多选）
- 选择单据类型（7 种，可多选）
- 日期起止（付款审批单=实际支付日期; 发票补录单=制单日期）
- 选择保存路径
- 每条记录一个 PDF，按 项目-标题 组织，不含银行回单
- 默认无头模式，可切换有界面模式

运行:
    python download_tool_gui.py

打包（单 exe + 外置浏览器）:
    python scripts/build_download_tool.py
"""

from __future__ import annotations

import asyncio
import os
import queue
import sys
import tempfile
import threading
from pathlib import Path

import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext

# ── frozen(exe) 环境：浏览器外置在同级 browsers/，缺失时自动下载 ──
def _resolve_browsers_dir() -> Path | None:
    """定位 exe 同级 browsers/ 目录（frozen 模式）。"""
    if not getattr(sys, "frozen", False):
        return None
    return Path(sys.executable).resolve().parent / "browsers"


def _ensure_browsers(browsers_dir: Path) -> bool:
    """确保 browsers/ 存在；缺失时调用 playwright 下载 chromium。

    使用国内镜像加速（默认官方 cdn.playwright.dev 在国内访问受限）：
      - 主镜像: https://cdn.npmmirror.com/binaries/playwright （已验证可用）
      - 备用:   https://mirrors.huaweicloud.com/playwright

    Returns:
        browsers/ 是否就绪。
    """
    if browsers_dir.exists():
        # 强制指向 exe 同级捆绑浏览器（不用 setdefault：用户系统若已设该变量且版本
        # 不一致，会忽略捆绑浏览器并报 Executable doesn't exist）
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browsers_dir)
        return True

    # 缺失 → 调用打包内的 playwright driver 下载 chromium（含 headless shell）
    import subprocess
    browsers_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["PLAYWRIGHT_BROWSERS_PATH"] = str(browsers_dir)
    # 国内镜像（若用户已设置 PLAYWRIGHT_DOWNLOAD_HOST 则优先使用）
    env.setdefault("PLAYWRIGHT_DOWNLOAD_HOST", "https://cdn.npmmirror.com/binaries/playwright")
    try:
        from playwright._impl._driver import compute_driver_executable
        node_exe, cli_js = compute_driver_executable()
    except Exception:
        node_exe, cli_js = "playwright", None  # 源码模式回退

    cmd = [node_exe, cli_js, "install", "chromium"] if cli_js else [node_exe, "install", "chromium"]
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=3600)
    if proc.returncode != 0:
        raise RuntimeError(f"浏览器下载失败:\n{proc.stderr[-500:]}")
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browsers_dir)
    return True

import config
from config import OUTPUT_DIR, ensure_directories
import auth as auth_mod
import navigator as navigator_mod
from download_payments import (
    PaymentDownloader,
    save_report,
    DEFAULT_DATE_START,
)
from logger import log_error

# ── 项目/单据类型选项（中文展示 → 公司代码 / 来源名） ──
PROJECT_OPTIONS = [
    ("示例商业管理（90000）", "90000"),
    ("茶溪（90002）", "90002"),
    ("园洲（90003）", "90003"),
    ("金湾（90001）", "90001"),
]
SOURCE_OPTIONS = [
    "差旅报销单",
    "业务招待报销单",
    "合同付款单",
    "合同分摊付款单",
    "付款单",
    "薪酬付款单",
    "资金划拨单",
    "发票补录单",
]


class DownloadToolGUI:
    """待付池会计付款单下载工具主窗口。"""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self._msg_queue: queue.Queue = queue.Queue()
        self._stop_event = threading.Event()
        self._worker: threading.Thread | None = None
        self._running = False
        self._captcha_result: dict | None = None
        self._captcha_done: threading.Event = threading.Event()

        root.title(f"待付池会计付款单下载工具 {config.APP_VERSION}")
        root.geometry("880x760")
        root.minsize(820, 680)

        self._build_ui()
        self._poll_queue()

    # ── UI 构建 ──

    def _build_ui(self) -> None:
        pad = {"padx": 8, "pady": 4}

        # 1. 登录信息区
        login = ttk.LabelFrame(self.root, text="登录信息", padding=8)
        login.pack(fill=tk.X, **pad)

        row = ttk.Frame(login)
        row.pack(fill=tk.X, pady=2)
        ttk.Label(row, text="用户名:").pack(side=tk.LEFT)
        self.username_var = tk.StringVar()
        ttk.Entry(row, textvariable=self.username_var, width=28).pack(side=tk.LEFT, padx=6)
        ttk.Label(row, text="密码:").pack(side=tk.LEFT, padx=(16, 0))
        self.password_var = tk.StringVar()
        ttk.Entry(row, textvariable=self.password_var, show="*", width=28).pack(side=tk.LEFT, padx=6)

        row2 = ttk.Frame(login)
        row2.pack(fill=tk.X, pady=2)
        ttk.Label(row2, text="门户地址:").pack(side=tk.LEFT)
        self.portal_var = tk.StringVar(value=config.PORTAL_URL)
        ttk.Entry(row2, textvariable=self.portal_var, width=46).pack(side=tk.LEFT, padx=6)
        ttk.Label(row2, text="FSSC地址:").pack(side=tk.LEFT, padx=(16, 0))
        self.fssc_var = tk.StringVar(value=config.FSSC_BASE_URL)
        ttk.Entry(row2, textvariable=self.fssc_var, width=40).pack(side=tk.LEFT, padx=6)

        # 2. 查询条件区
        cond = ttk.LabelFrame(self.root, text="查询条件", padding=8)
        cond.pack(fill=tk.X, **pad)

        # 项目
        proj_frame = ttk.Frame(cond)
        proj_frame.pack(fill=tk.X, pady=2)
        ttk.Label(proj_frame, text="项目:").pack(side=tk.LEFT)
        self.project_vars = {}
        for label, code in PROJECT_OPTIONS:
            v = tk.BooleanVar(value=True)
            self.project_vars[code] = v
            ttk.Checkbutton(proj_frame, text=label, variable=v).pack(side=tk.LEFT, padx=6)

        # 单据类型
        src_frame = ttk.Frame(cond)
        src_frame.pack(fill=tk.X, pady=2)
        ttk.Label(src_frame, text="单据类型:").pack(side=tk.LEFT)
        self.source_vars = {}
        for s in SOURCE_OPTIONS:
            v = tk.BooleanVar(value=True)
            self.source_vars[s] = v
            ttk.Checkbutton(src_frame, text=s, variable=v).pack(side=tk.LEFT, padx=6)

        # 日期
        date_frame = ttk.Frame(cond)
        date_frame.pack(fill=tk.X, pady=2)
        ttk.Label(date_frame, text="日期起止:").pack(side=tk.LEFT)
        ttk.Label(date_frame, text="自").pack(side=tk.LEFT, padx=(6, 2))
        self.date_start_var = tk.StringVar(value=DEFAULT_DATE_START)
        ttk.Entry(date_frame, textvariable=self.date_start_var, width=12).pack(side=tk.LEFT)
        ttk.Label(date_frame, text="至").pack(side=tk.LEFT, padx=(10, 2))
        self.date_end_var = tk.StringVar(value="")
        ttk.Entry(date_frame, textvariable=self.date_end_var, width=12).pack(side=tk.LEFT)
        ttk.Label(date_frame, text="(付款审批单=实际支付日期; 发票补录单=制单日期; 留空=不限)",
                  foreground="#666666").pack(side=tk.LEFT, padx=(8, 0))

        # 3. 输出与模式
        out = ttk.LabelFrame(self.root, text="输出设置", padding=8)
        out.pack(fill=tk.X, **pad)

        row3 = ttk.Frame(out)
        row3.pack(fill=tk.X, pady=2)
        ttk.Label(row3, text="保存路径:").pack(side=tk.LEFT)
        self.path_var = tk.StringVar(value=str(OUTPUT_DIR))
        ttk.Entry(row3, textvariable=self.path_var, width=60).pack(side=tk.LEFT, padx=6)
        ttk.Button(row3, text="选择…", command=self._select_path).pack(side=tk.LEFT)

        row4 = ttk.Frame(out)
        row4.pack(fill=tk.X, pady=2)
        self.headless_var = tk.BooleanVar(value=True)  # 默认无头
        ttk.Checkbutton(row4, text="无头模式（后台运行，不显示浏览器）", variable=self.headless_var).pack(side=tk.LEFT)
        self.debug_var = tk.BooleanVar(value=False)  # 默认关闭
        ttk.Checkbutton(
            row4,
            text="DEBUG 日志（排查问题用，详细日志写入 logs/debug.log）",
            variable=self.debug_var,
        ).pack(side=tk.LEFT, padx=(20, 0))

        # 3.5 银行回单匹配
        match_frame = ttk.LabelFrame(self.root, text="银行回单匹配（金额一致 + 付款人账户名称一致）", padding=8)
        match_frame.pack(fill=tk.X, **pad)

        row5 = ttk.Frame(match_frame)
        row5.pack(fill=tk.X, pady=2)
        ttk.Label(row5, text="回单PDF目录:").pack(side=tk.LEFT)
        self.receipts_dir_var = tk.StringVar()
        ttk.Entry(row5, textvariable=self.receipts_dir_var, width=42).pack(side=tk.LEFT, padx=6)
        ttk.Button(row5, text="选择…", command=self._select_receipt_dir).pack(side=tk.LEFT)
        self.match_btn = ttk.Button(row5, text="开始匹配", command=self._start_match)
        self.match_btn.pack(side=tk.LEFT, padx=(12, 0))
        self.match_merge_btn = ttk.Button(row5, text="匹配+合并",
                                          command=lambda: self._start_match(merge=True))
        self.match_merge_btn.pack(side=tk.LEFT, padx=(6, 0))

        match_hint = ttk.Label(
            match_frame,
            text="匹配对象: 保存路径下 download_payments/下载报告.json（先完成一次下载）；"
                 "「匹配+合并」将一致记录的回单并入付款单（按付款单号，发票补录单不合并）",
            foreground="#666666",
        )
        match_hint.pack(anchor=tk.W)

        # 4. 控制区
        ctrl = ttk.Frame(self.root)
        ctrl.pack(fill=tk.X, **pad)
        self.start_btn = ttk.Button(ctrl, text="开始下载", command=self._start)
        self.start_btn.pack(side=tk.LEFT, padx=4)
        self.stop_btn = ttk.Button(ctrl, text="停止", command=self._stop, state=tk.DISABLED)
        self.stop_btn.pack(side=tk.LEFT, padx=4)
        self.progress_var = tk.StringVar(value="就绪")
        ttk.Label(ctrl, textvariable=self.progress_var).pack(side=tk.LEFT, padx=12)

        # 5. 日志区
        log_frame = ttk.LabelFrame(self.root, text="运行日志", padding=4)
        log_frame.pack(fill=tk.BOTH, expand=True, **pad)
        self.log_text = scrolledtext.ScrolledText(log_frame, height=16, state=tk.DISABLED, wrap=tk.WORD)
        self.log_text.pack(fill=tk.BOTH, expand=True)

        # 6. 状态栏
        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(self.root, textvariable=self.status_var, relief=tk.SUNKEN, anchor=tk.W).pack(fill=tk.X, side=tk.BOTTOM)

    # ── 界面辅助 ──

    def _select_path(self) -> None:
        path = filedialog.askdirectory(title="选择保存路径")
        if path:
            self.path_var.set(path)

    def _append_log(self, line: str) -> None:
        self.log_text.config(state=tk.NORMAL)
        self.log_text.insert(tk.END, line + "\n")
        self.log_text.see(tk.END)
        self.log_text.config(state=tk.DISABLED)

    def _set_running(self, running: bool) -> None:
        self._running = running
        self.start_btn.config(state=tk.DISABLED if running else tk.NORMAL)
        self.stop_btn.config(state=tk.NORMAL if running else tk.DISABLED)
        self.match_btn.config(state=tk.DISABLED if running else tk.NORMAL)
        self.match_merge_btn.config(state=tk.DISABLED if running else tk.NORMAL)

    def _poll_queue(self) -> None:
        """从消息队列轮询日志/状态，刷新 UI。"""
        try:
            while True:
                kind, payload = self._msg_queue.get_nowait()
                if kind == "log":
                    self._append_log(payload)
                elif kind == "status":
                    self.status_var.set(payload)
                elif kind == "progress":
                    self.progress_var.set(payload)
                elif kind == "captcha":
                    self._show_captcha_dialog(payload)
                elif kind == "done":
                    self._set_running(False)
                    self.status_var.set("完成")
                    self._append_log(payload)
                    messagebox.showinfo("完成", payload)
                elif kind == "stopped":
                    self._set_running(False)
                    self.status_var.set("已停止")
                    self._append_log(payload)
                elif kind == "error":
                    self._set_running(False)
                    self.status_var.set("失败")
                    messagebox.showerror("错误", payload)
        except queue.Empty:
            pass
        self.root.after(200, self._poll_queue)

    # ── 任务控制 ──

    def _start(self) -> None:
        if self._running:
            return

        # 校验输入
        username = self.username_var.get().strip()
        password = self.password_var.get()
        portal = self.portal_var.get().strip()
        fssc = self.fssc_var.get().strip()
        if not username or not password:
            messagebox.showwarning("提示", "请填写用户名和密码")
            return
        if not portal or not fssc:
            messagebox.showwarning("提示", "请填写门户地址和 FSSC 地址")
            return
        if not (self.date_start_var.get().strip() or self.date_end_var.get().strip()):
            messagebox.showwarning("提示", "请填写日期起止（付款审批单=实际支付日期; 发票补录单=制单日期）")
            return

        selected_codes = {code for code, v in self.project_vars.items() if v.get()}
        selected_sources = [s for s, v in self.source_vars.items() if v.get()]
        if not selected_codes:
            messagebox.showwarning("提示", "请至少选择一个项目")
            return
        if not selected_sources:
            messagebox.showwarning("提示", "请至少选择一种单据类型")
            return

        save_path = Path(self.path_var.get().strip() or str(OUTPUT_DIR))
        save_path.mkdir(parents=True, exist_ok=True)

        job = {
            "username": username,
            "password": password,
            "portal": portal,
            "fssc": fssc,
            "date_start": self.date_start_var.get().strip(),
            "date_end": self.date_end_var.get().strip(),
            "sources": selected_sources,
            "target_codes": selected_codes,
            "output_dir": save_path,
            "headless": self.headless_var.get(),
            "debug": self.debug_var.get(),
            "browsers_dir": _resolve_browsers_dir(),
        }

        self._msg_queue.put(("log", "开始下载任务…"))
        self._msg_queue.put(("status", "运行中"))
        self._set_running(True)
        self._stop_event.clear()
        self._worker = threading.Thread(target=self._run_job, args=(job,), daemon=True)
        self._worker.start()

    def _stop(self) -> None:
        if not self._running:
            return
        self._stop_event.set()
        self.status_var.set("正在停止…（等待当前步骤完成）")
        self._append_log("收到停止请求…")

    # ── 银行回单匹配 ──

    def _select_receipt_dir(self) -> None:
        path = filedialog.askdirectory(title="选择银行回单 PDF 目录")
        if path:
            self.receipts_dir_var.set(path)

    def _start_match(self, merge: bool = False) -> None:
        """启动回单匹配后台任务（与下载互斥）。

        Args:
            merge: True 时匹配完成后把回单与付款单按付款单号合并。
        """
        if self._running:
            return

        report = (
            Path(self.path_var.get().strip() or str(OUTPUT_DIR))
            / "download_payments" / "下载报告.json"
        )
        if not report.exists():
            messagebox.showwarning("提示", f"未找到下载报告:\n{report}\n请先完成一次下载")
            return
        receipts_dir = self.receipts_dir_var.get().strip()
        if not receipts_dir:
            messagebox.showwarning("提示", "请选择回单 PDF 目录")
            return
        if not Path(receipts_dir).exists():
            messagebox.showwarning("提示", f"回单目录不存在:\n{receipts_dir}")
            return

        self._msg_queue.put(("log", "开始回单匹配…" + ("（匹配后合并）" if merge else "")))
        self._msg_queue.put(("status", "匹配中"))
        self._set_running(True)
        job = {"report": report, "receipts_dir": receipts_dir, "merge": merge}
        threading.Thread(target=self._run_match_job, args=(job,), daemon=True).start()

    def _run_match_job(self, job: dict) -> None:
        """后台线程：回单切分 → 金额+付款人身份匹配 → （可选）付款单+回单合并 → 报告。"""
        try:
            from receipt_matcher import (
                ST_MATCHED,
                collect_receipt_pdfs,
                generate_xlsx_report,
                load_records_from_report,
                match_records,
                merge_all_matched,
                print_summary,
            )

            report_path = Path(job["report"])
            out_root = report_path.parent / "回单匹配"
            matched_dir = out_root / "已匹配"

            self._log(f"读取下载报告: {report_path}")
            entries = load_records_from_report(report_path)
            if not entries:
                self._msg_queue.put(("error", "下载报告为空或解析失败，请先完成一次下载"))
                return

            receipt_pdfs = collect_receipt_pdfs(Path(job["receipts_dir"]))
            self._log(f"记录 {len(entries)} 条，回单 PDF {len(receipt_pdfs)} 个")
            if not receipt_pdfs:
                self._msg_queue.put(("error", "回单目录中没有 PDF 文件"))
                return

            self._msg_queue.put(("progress", "回单切分与匹配中…"))
            outcomes = match_records(entries, receipt_pdfs, matched_dir=matched_dir)

            report_xlsx = out_root / "回单匹配报告.xlsx"
            ok = generate_xlsx_report(outcomes, report_xlsx)
            counter = print_summary(outcomes)
            matched_n = counter.get(ST_MATCHED, 0)

            merge_line = ""
            if job.get("merge"):
                self._msg_queue.put(("progress", "付款单+回单合并中…"))
                merge_stats = merge_all_matched(
                    outcomes, out_root / "已合并",
                    download_root=report_path.parent,
                )
                merge_line = (
                    f"\n已合并付款单+回单 {merge_stats['merged']} 条"
                    f"（发票补录单不合并）: {out_root / '已合并'}"
                )
                self._log(f"付款单+回单合并完成: {merge_stats['merged']} 条")

            self._msg_queue.put(("progress", f"匹配完成 {matched_n}/{len(outcomes)}"))
            if ok:
                summary = (
                    f"回单匹配完成：一致 {matched_n}/{len(outcomes)} 条。\n"
                    f"报告: {report_xlsx}\n"
                    f"已匹配回单切片: {matched_dir}"
                    f"{merge_line}"
                )
                self._msg_queue.put(("done", summary))
            else:
                self._msg_queue.put(("error", "报告生成失败（缺少 openpyxl 库）"))
        except Exception as e:
            log_error("回单匹配任务异常", e)
            self._msg_queue.put(("error", f"匹配异常: {e}"))

    # ── 后台任务 ──

    def _run_job(self, job: dict) -> None:
        try:
            asyncio.run(self._async_job(job))
        except Exception as e:
            log_error("GUI任务异常", e)
            self._msg_queue.put(("error", f"任务异常: {e}"))

    def _log(self, msg: str) -> None:
        self._msg_queue.put(("log", msg))

    # ── 验证码手动输入 ──

    def _captcha_handler(self, image_bytes: bytes) -> str | None:
        """验证码处理回调（在后台工作线程中由 auth 调用）。

        将验证码图片交给主线程弹窗显示，等待用户输入后返回。

        Args:
            image_bytes: 验证码图片原始字节。

        Returns:
            用户输入的验证码；放弃/失败返回 None。
        """
        # 保存临时图片供主线程读取
        tmp_png = Path(tempfile.gettempdir()) / f"captcha_{os.getpid()}.png"
        try:
            tmp_png.write_bytes(image_bytes)
        except Exception as e:
            log_error("保存验证码图片", e)
            return None

        # 主线程弹窗阻塞等待用户输入
        # 注意：result/done 必须在入队之前赋值——主线程 poll 到 captcha 消息后
        # 会立即读取 self._captcha_result/_captcha_done；若入队后才赋值，
        # 存在 set 到旧 Event、新 Event 空等 3 分钟超时的竞态
        result: dict = {"value": None}
        done = threading.Event()
        self._captcha_result = result
        self._captcha_done = done
        self._msg_queue.put(("captcha", str(tmp_png)))
        done.wait(timeout=180)  # 最多等 3 分钟
        self._captcha_result = None
        try:
            tmp_png.unlink(missing_ok=True)
        except Exception:
            pass
        return result["value"]

    def _show_captcha_dialog(self, image_path: str) -> None:
        """主线程：显示验证码图片弹窗，输入后写入结果并唤醒工作线程。"""
        top = tk.Toplevel(self.root)
        top.title("请输入验证码")
        top.geometry("380x230")
        top.resizable(False, False)
        top.transient(self.root)
        top.grab_set()  # 模态

        ttk.Label(top, text="请在下方输入图片中的验证码：").pack(pady=(12, 6))
        try:
            from PIL import Image, ImageTk
            img = Image.open(image_path)
            img = img.convert("RGB")
            # 限制显示尺寸（最多 200px 高）
            w, h = img.size
            scale = min(1.0, 200 / h)
            img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
            photo = ImageTk.PhotoImage(img)
            lbl = ttk.Label(top, image=photo)
            lbl.image = photo  # 保持引用
            lbl.pack(pady=4)
        except Exception as e:
            log_error("显示验证码图片", e)
            ttk.Label(top, text="（无法显示验证码图片，请查看浏览器）").pack(pady=8)

        entry_var = tk.StringVar()
        entry = ttk.Entry(top, textvariable=entry_var, width=24, font=("Consolas", 14))
        entry.pack(pady=8)
        entry.focus_set()

        def on_submit() -> None:
            val = entry_var.get().strip()
            if not val:
                messagebox.showwarning("提示", "请输入验证码", parent=top)
                return
            if self._captcha_result is not None:
                self._captcha_result["value"] = val
            self._captcha_done.set()
            top.destroy()

        def on_cancel() -> None:
            if self._captcha_result is not None:
                self._captcha_result["value"] = None
            self._captcha_done.set()
            top.destroy()

        btn_frame = ttk.Frame(top)
        btn_frame.pack(pady=6)
        ttk.Button(btn_frame, text="确定", command=on_submit, width=10).pack(side=tk.LEFT, padx=6)
        ttk.Button(btn_frame, text="取消", command=on_cancel, width=10).pack(side=tk.LEFT, padx=6)
        entry.bind("<Return>", lambda _e: on_submit())
        top.protocol("WM_DELETE_WINDOW", on_cancel)

    async def _async_job(self, job: dict) -> None:
        # 覆盖地址（config/auth/navigator 均在 import 时快照，需同步更新）
        config.PORTAL_URL = job["portal"]
        config.FSSC_BASE_URL = job["fssc"]
        config.FSSC_URL = job["fssc"]
        config.FSSC_LOGIN_URL = f"{job['fssc']}/login"
        auth_mod.PORTAL_URL = job["portal"]
        auth_mod.FSSC_URL = job["fssc"]
        navigator_mod.PORTAL_URL = job["portal"]
        navigator_mod.FSSC_BASE_URL = job["fssc"]

        # DEBUG 日志开关（勾选后详细排障日志写入 logs/debug.log）
        debug_log_path = ""
        if job.get("debug"):
            from logger import enable_debug_logging
            debug_log_path = enable_debug_logging()
            self._log(f"DEBUG 日志已开启: {debug_log_path}")

        # 浏览器就绪检查（frozen 模式缺失时自动下载）
        browsers_dir = job.get("browsers_dir")
        if browsers_dir is not None:
            try:
                await asyncio.to_thread(_ensure_browsers, browsers_dir)
                self._log(f"浏览器就绪: {browsers_dir}")
            except Exception as e:
                self._msg_queue.put(("error", f"浏览器准备失败: {e}"))
                return

        ensure_directories()
        bm = None
        try:
            from browser_manager import BrowserManager
            bm = BrowserManager(headless=job["headless"])
            await bm.start()

            from auth import AuthManager
            auth = AuthManager(
                bm,
                username=job["username"],
                password=job["password"],
                captcha_handler=self._captcha_handler,
            )
            self._log("正在登录…")
            if not await auth.login():
                if self._stop_event.is_set():
                    self._msg_queue.put(("stopped", "任务已停止（登录阶段）"))
                else:
                    self._msg_queue.put(("error", "登录失败，请检查用户名/密码/验证码"))
                return
            if self._stop_event.is_set():
                self._msg_queue.put(("stopped", "任务已停止（登录完成后立即响应）"))
                return

            from navigator import Navigator
            nav = Navigator(bm, username=job["username"], password=job["password"])
            self._log("正在进入付款池会计…")
            if not await nav.navigate_to_target():
                if self._stop_event.is_set():
                    self._msg_queue.put(("stopped", "任务已停止（导航阶段）"))
                else:
                    self._msg_queue.put(("error", "导航到付款池会计失败"))
                return
            if self._stop_event.is_set():
                self._msg_queue.put(("stopped", "任务已停止（导航完成后立即响应）"))
                return

            downloader = PaymentDownloader(
                bm,
                date_start=job["date_start"],
                date_end=job["date_end"],
                sources=job["sources"],
                output_dir=job["output_dir"],
                target_codes=job["target_codes"],
                log_callback=self._log,
                stop_event=self._stop_event,
            )
            self._msg_queue.put(("progress", "提取记录中…"))
            results = await downloader.run()

            if self._stop_event.is_set():
                self._msg_queue.put(("stopped", "任务已停止，浏览器已关闭"))
                return

            save_report(results, downloader.out_root)
            completed = sum(1 for r in results if r.get("status") == "completed")
            skipped = sum(1 for r in results if r.get("status") == "skipped")
            failed = sum(1 for r in results if r.get("status") == "failed")
            summary = (
                f"下载完成：共 {len(results)} 条，完成 {completed}，"
                f"跳过(已存在) {skipped}，失败 {failed}。\n"
                f"输出目录: {downloader.out_root}"
            )
            self._msg_queue.put(("progress", f"完成 {completed}/{len(results)}"))
            self._msg_queue.put(("done", summary))
        finally:
            if bm is not None:
                try:
                    # 关闭加超时保护：浏览器关闭挂起会卡死工作线程，
                    # 导致停止/完成后按钮永不复位
                    await asyncio.wait_for(bm.close(), timeout=15)
                except asyncio.TimeoutError:
                    log_error("关闭浏览器超时", "15s 内未完成，跳过（进程将随任务结束回收）")
                except Exception as e:
                    log_error("关闭浏览器", e)
            if debug_log_path:
                from logger import disable_debug_logging
                disable_debug_logging()


def main() -> None:
    root = tk.Tk()
    DownloadToolGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
