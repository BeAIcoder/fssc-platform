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
import uuid
from pathlib import Path

import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext

# ── frozen(exe) 环境：浏览器外置在同级 browsers/，缺失时自动下载 ──
def _resolve_browsers_dir() -> Path | None:
    """定位 exe 同级 browsers/ 目录（frozen 模式）。"""
    if not getattr(sys, "frozen", False):
        return None
    return Path(sys.executable).resolve().parent / "browsers"


from browser_manager import ensure_browsers as _ensure_browsers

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

# ── 项目/单据类型选项（中文展示 → 公司代码 / 来源名），来自 config ──
PROJECT_OPTIONS = list(config.PROJECT_OPTIONS)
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

# 验证码弹窗：最多等待时长（秒）与放大后的目标显示宽度
# 原图约 93×30，1:1 显示几乎无法辨认，是"验证码输错→提示密码错误"的主因之一
CAPTCHA_DIALOG_TIMEOUT_S = 180
CAPTCHA_DISPLAY_WIDTH = 372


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
        # 当前验证码请求的令牌：过期弹窗不得把结果写入下一次请求
        self._captcha_token: str | None = None
        self._captcha_dialog: tk.Toplevel | None = None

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
        self.username_entry = ttk.Entry(row, textvariable=self.username_var, width=28)
        self.username_entry.pack(side=tk.LEFT, padx=6)
        ttk.Label(row, text="密码:").pack(side=tk.LEFT, padx=(16, 0))
        self.password_var = tk.StringVar()
        self.password_entry = ttk.Entry(row, textvariable=self.password_var, show="*", width=28)
        self.password_entry.pack(side=tk.LEFT, padx=6)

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
        ttk.Button(row3, text="打开目录", command=self._open_output_dir).pack(side=tk.LEFT, padx=(6, 0))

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

    def _resolve_output_dir(self) -> Path:
        """解析界面保存路径：绝对路径原样；相对路径按工作目录/exe 目录取实际存在者。"""
        raw = self.path_var.get().strip() or str(OUTPUT_DIR)
        p = Path(raw)
        if p.is_absolute():
            return p
        cwd_candidate = Path.cwd() / p
        if cwd_candidate.exists():
            return cwd_candidate
        base_candidate = Path(config.BASE_DIR) / p
        return base_candidate if base_candidate.exists() else cwd_candidate

    def _open_output_dir(self) -> None:
        """在资源管理器中打开当前保存路径（不存在则先创建）。"""
        target = self._resolve_output_dir()
        try:
            target.mkdir(parents=True, exist_ok=True)
            opener = getattr(os, "startfile", None)
            if opener is None:
                messagebox.showinfo("保存路径", str(target))
                return
            opener(str(target))
            self._append_log(f"已打开目录: {target}")
        except Exception as e:
            messagebox.showerror("打开目录失败", f"{target}\n{e}")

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
        """从消息队列轮询日志/状态，刷新 UI。

        关键：单条消息处理异常不能终止轮询。旧实现只捕获 queue.Empty，
        弹窗等回调一旦抛异常，after 链就断了——后续 captcha/done/error
        永远不处理，界面卡在"运行中"，用户只能重启程序。
        """
        try:
            while True:
                try:
                    kind, payload = self._msg_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    self._handle_message(kind, payload)
                except Exception as e:
                    log_error("处理界面消息失败", e)
        finally:
            try:
                self.root.after(200, self._poll_queue)
            except tk.TclError:
                pass  # 主窗口已关闭

    def _handle_message(self, kind: str, payload) -> None:
        """分发并处理单条后台消息。"""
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
            if str(payload).startswith("登录"):
                # 登录失败后直接把光标放回密码框并全选，方便立即重试
                entry = getattr(self, "password_entry", None)
                if entry is not None:
                    try:
                        entry.focus_set()
                        entry.select_range(0, tk.END)
                    except Exception:
                        pass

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
        # 若正在等待验证码输入，立即取消弹窗，避免工作线程继续空等
        self._cancel_captcha_dialog()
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
            用户输入的验证码；取消/超时返回 None；
            点击"换一张"返回 auth.CAPTCHA_REFRESH。
        """
        # 唯一临时文件名：固定文件名会在多次尝试间互相覆盖
        tmp_png: Path | None = None
        try:
            fd, tmp_name = tempfile.mkstemp(
                prefix="captcha_",
                suffix=".png",
                dir=str(Path(tempfile.gettempdir())),
            )
            tmp_png = Path(tmp_name)
            os.close(fd)
            tmp_png.write_bytes(image_bytes)
        except Exception as e:
            log_error("保存验证码图片", e)
            if tmp_png is not None:
                try:
                    tmp_png.unlink(missing_ok=True)
                except Exception:
                    pass
            return None

        # 主线程弹窗阻塞等待用户输入
        # 注意：result/done 必须在入队之前赋值——主线程 poll 到 captcha 消息后
        # 会立即读取 self._captcha_result/_captcha_done；若入队后才赋值，
        # 存在 set 到旧 Event、新 Event 空等超时的竞态。
        result: dict = {"value": None}
        done = threading.Event()
        token = uuid.uuid4().hex
        self._captcha_token = token
        self._captcha_result = result
        self._captcha_done = done
        self._msg_queue.put(("captcha", {"path": str(tmp_png), "token": token}))

        done.wait(timeout=CAPTCHA_DIALOG_TIMEOUT_S)
        # 只清理本次请求的状态，避免误清下一次弹窗的句柄
        if self._captcha_result is result:
            self._captcha_result = None
            self._captcha_token = None
        try:
            tmp_png.unlink(missing_ok=True)
        except Exception:
            pass
        return result["value"]

    def _cancel_captcha_dialog(self) -> None:
        """关闭当前验证码弹窗并唤醒工作线程（停止任务时使用）。"""
        top = getattr(self, "_captcha_dialog", None)
        if top is not None:
            try:
                if top.winfo_exists():
                    top.destroy()
            except Exception:
                pass
            self._captcha_dialog = None
        result = getattr(self, "_captcha_result", None)
        if result is not None:
            result["value"] = None
        done = getattr(self, "_captcha_done", None)
        if done is not None:
            done.set()

    def _show_captcha_dialog(self, payload) -> None:
        """主线程：显示验证码图片弹窗，输入后写入结果并唤醒工作线程。

        Args:
            payload: ``{"path": 图片路径, "token": 请求令牌}``；
                兼容旧版直接传入路径字符串。
        """
        if isinstance(payload, dict):
            image_path = str(payload.get("path", ""))
            token = payload.get("token")
        else:
            image_path = str(payload)
            token = getattr(self, "_captcha_token", None)

        # 过期消息（上一次登录尝试留下的验证码）直接丢弃
        if token is not None and getattr(self, "_captcha_token", None) != token:
            log_error("验证码弹窗", "忽略过期的验证码请求")
            return

        result = getattr(self, "_captcha_result", None)
        done = getattr(self, "_captcha_done", None)
        if result is None or done is None:
            log_error("验证码弹窗", "没有等待中的验证码请求")
            return

        # 同一时刻只保留一个验证码窗口
        old = getattr(self, "_captcha_dialog", None)
        if old is not None:
            try:
                if old.winfo_exists():
                    old.destroy()
            except Exception:
                pass

        top = tk.Toplevel(self.root)
        self._captcha_dialog = top
        top.title("请输入验证码")
        top.geometry("440x330")
        top.resizable(False, False)
        top.transient(self.root)

        ttk.Label(top, text="请输入图片中的验证码：").pack(pady=(14, 8))

        # 原图约 93×30，必须放大显示，否则很难辨认
        try:
            from PIL import Image, ImageTk
            img = Image.open(image_path)
            img = img.convert("RGB")
            w, h = img.size
            scale = max(1.0, CAPTCHA_DISPLAY_WIDTH / max(w, 1))
            scale = min(scale, 6.0)
            img = img.resize(
                (max(1, int(w * scale)), max(1, int(h * scale))),
                Image.LANCZOS,
            )
            photo = ImageTk.PhotoImage(img)
            lbl = ttk.Label(top, image=photo, relief=tk.SOLID, borderwidth=1)
            lbl.image = photo  # 保持引用
            lbl.pack(pady=4)
        except Exception as e:
            log_error("显示验证码图片", e)
            ttk.Label(top, text="（无法显示验证码图片，请点“换一张”重试）").pack(pady=8)

        entry_var = tk.StringVar()
        entry = ttk.Entry(
            top, textvariable=entry_var, width=24,
            font=("Consolas", 16), justify=tk.CENTER,
        )
        entry.pack(pady=10)
        entry.focus_set()

        finished = {"done": False}

        def finish(value) -> None:
            if finished["done"]:
                return
            finished["done"] = True
            # 仅当仍是本次请求时才写结果，防止过期弹窗污染下一次登录
            if getattr(self, "_captcha_token", None) == token and \
                    getattr(self, "_captcha_result", None) is result:
                result["value"] = value
            done.set()
            try:
                if top.winfo_exists():
                    top.destroy()
            except Exception:
                pass
            if getattr(self, "_captcha_dialog", None) is top:
                self._captcha_dialog = None

        def on_submit() -> None:
            val = entry_var.get().strip()
            if not val:
                messagebox.showwarning("提示", "请输入验证码", parent=top)
                return
            finish(val)

        def on_cancel() -> None:
            finish(None)

        def on_refresh() -> None:
            finish(auth_mod.CAPTCHA_REFRESH)

        btn_frame = ttk.Frame(top)
        btn_frame.pack(pady=8)
        ttk.Button(btn_frame, text="确定", command=on_submit, width=9).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="换一张", command=on_refresh, width=9).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="取消", command=on_cancel, width=9).pack(side=tk.LEFT, padx=5)

        ttk.Label(
            top,
            text=f"看不清请点“换一张”；{CAPTCHA_DIALOG_TIMEOUT_S} 秒未操作将自动关闭",
            foreground="#666666",
        ).pack(pady=(0, 8))

        entry.bind("<Return>", lambda _e: on_submit())
        top.bind("<Escape>", lambda _e: on_cancel())
        top.protocol("WM_DELETE_WINDOW", on_cancel)

        # 到点自动关闭：否则工作线程空等，残留窗口还会抢走后续焦点
        top.after(CAPTCHA_DIALOG_TIMEOUT_S * 1000, on_cancel)

        # 等窗口真正可见后再 grab，避免 "grab failed: window not viewable"
        try:
            top.update_idletasks()
            # 以主窗口为中心，避免出现在 +0+0 被主窗口/其他窗口挡住
            try:
                self.root.update_idletasks()
                rx, ry = self.root.winfo_rootx(), self.root.winfo_rooty()
                rw, rh = self.root.winfo_width(), self.root.winfo_height()
                x = rx + (rw - 440) // 2
                y = ry + (rh - 330) // 2
                top.geometry(f"440x330+{x}+{y}")
            except tk.TclError:
                top.geometry("440x330")
            top.deiconify()
            top.attributes("-topmost", True)
            top.lift()
            top.focus_force()
            top.grab_set()
        except tk.TclError as e:
            log_error("验证码弹窗设置模态", e)
        entry.focus_set()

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
                    detail = (getattr(auth, "last_error", "") or "").strip()
                    if detail:
                        msg = f"登录失败：{detail}"
                        if "用户名或密码错误" in detail:
                            msg += (
                                "\n\n提示：验证码输入错误时，网站也会提示"
                                "“用户名或密码错误”。请重新输入验证码后再试；"
                                "若连续多次失败，请等待几分钟再试（避免账号被临时锁定）。"
                            )
                    else:
                        msg = "登录失败，请检查用户名/密码/验证码"
                    self._msg_queue.put(("error", msg))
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
                    self._msg_queue.put(("error", nav.failure_message()))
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
