#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""业主租金台账工具（GUI）

基于 owner_rent_ledger.py 的桌面小工具：
- 登录用户名/密码（默认取自 .env 加密凭据，可在界面修改）
- 门户/FSSC 地址默认读取 .env，可在界面修改
- 租金收款方关键词（默认：某业主）
- 实际支付日期起止（默认 2018-01-01 至今）
- 业务来源多选（默认付款池全部来源）
- 每条记录下载付款流程审批单，解析付款费用归属周期
- 产出：Excel 台账 + 审批单合订 PDF + 台账报告.json
- 默认无头模式，可切换有界面模式；验证码弹窗手动输入

运行:
    python owner_rent_gui.py

打包（单 exe + 外置浏览器）:
    python scripts/build_owner_rent_tool.py
"""

from __future__ import annotations

import asyncio
import os
import queue
import sys
import tempfile
import threading
from datetime import date
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

# ── frozen(exe) 环境：浏览器外置在同级 browsers/，缺失时自动下载 ──
def _resolve_browsers_dir() -> Path | None:
    """定位 exe 同级 browsers/ 目录（frozen 模式）。"""
    if not getattr(sys, "frozen", False):
        return None
    return Path(sys.executable).resolve().parent / "browsers"


from browser_manager import ensure_browsers as _ensure_browsers

import config
from config import ensure_directories
import auth as auth_mod
import navigator as navigator_mod
from logger import log_error

# 凭据预填取自 .env（ENC: 透明解密）；源码不存储任何口令
DEFAULT_USERNAME = config.USERNAME
DEFAULT_PASSWORD = config.PASSWORD

SOURCE_OPTIONS = [
    "资金划拨单",
    "差旅报销单",
    "合同付款单",
    "付款单",
    "薪酬计提单",
    "薪酬付款单",
    "业务招待报销单",
    "合同分摊付款单",
    "借款单",
    "分摊费用付款单",
    "还款单",
    "商户结算单",
]


class OwnerRentGUI:
    """业主租金台账工具主窗口。"""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self._msg_queue: queue.Queue = queue.Queue()
        self._stop_event = threading.Event()
        self._running = False
        self._captcha_result: dict | None = None
        self._captcha_done: threading.Event = threading.Event()
        self._last_output: Path | None = None

        root.title("业主租金台账及付款单审批工具 v1.0")
        root.geometry("900x800")
        root.minsize(840, 720)

        self._build_ui()
        self._poll_queue()

    # ── UI 构建 ──

    def _build_ui(self) -> None:
        pad = {"padx": 8, "pady": 4}

        # 1. 登录信息
        login = ttk.LabelFrame(self.root, text="登录信息", padding=8)
        login.pack(fill=tk.X, **pad)
        row = ttk.Frame(login)
        row.pack(fill=tk.X, pady=2)
        ttk.Label(row, text="用户名:").pack(side=tk.LEFT)
        self.username_var = tk.StringVar(value=DEFAULT_USERNAME)
        ttk.Entry(row, textvariable=self.username_var, width=22).pack(side=tk.LEFT, padx=6)
        ttk.Label(row, text="密码:").pack(side=tk.LEFT, padx=(16, 0))
        self.password_var = tk.StringVar(value=DEFAULT_PASSWORD)
        ttk.Entry(row, textvariable=self.password_var, show="*", width=22).pack(side=tk.LEFT, padx=6)

        row2 = ttk.Frame(login)
        row2.pack(fill=tk.X, pady=2)
        ttk.Label(row2, text="门户地址:").pack(side=tk.LEFT)
        self.portal_var = tk.StringVar(value=config.PORTAL_URL)
        ttk.Entry(row2, textvariable=self.portal_var, width=40).pack(side=tk.LEFT, padx=6)
        ttk.Label(row2, text="FSSC地址:").pack(side=tk.LEFT, padx=(16, 0))
        self.fssc_var = tk.StringVar(value=config.FSSC_BASE_URL)
        ttk.Entry(row2, textvariable=self.fssc_var, width=36).pack(side=tk.LEFT, padx=6)

        # 2. 查询条件
        cond = ttk.LabelFrame(self.root, text="查询条件", padding=8)
        cond.pack(fill=tk.X, **pad)

        row3 = ttk.Frame(cond)
        row3.pack(fill=tk.X, pady=2)
        ttk.Label(row3, text="租金收款方:").pack(side=tk.LEFT)
        self.payee_var = tk.StringVar(value=config.OWNER_PAYEE)
        ttk.Entry(row3, textvariable=self.payee_var, width=24).pack(side=tk.LEFT, padx=6)
        ttk.Label(row3, text="(付款对象名称包含该关键词即计入台账)",
                  foreground="#666666").pack(side=tk.LEFT)

        row4 = ttk.Frame(cond)
        row4.pack(fill=tk.X, pady=2)
        ttk.Label(row4, text="日期起止:").pack(side=tk.LEFT)
        ttk.Label(row4, text="自").pack(side=tk.LEFT, padx=(6, 2))
        self.date_start_var = tk.StringVar(value="2018-01-01")
        ttk.Entry(row4, textvariable=self.date_start_var, width=12).pack(side=tk.LEFT)
        ttk.Label(row4, text="至").pack(side=tk.LEFT, padx=(10, 2))
        self.date_end_var = tk.StringVar(value=date.today().strftime("%Y-%m-%d"))
        ttk.Entry(row4, textvariable=self.date_end_var, width=12).pack(side=tk.LEFT)
        ttk.Label(row4, text="(实际支付日期；留空=至今)",
                  foreground="#666666").pack(side=tk.LEFT, padx=(8, 0))

        src_frame = ttk.Frame(cond)
        src_frame.pack(fill=tk.X, pady=2)
        ttk.Label(src_frame, text="业务来源:").pack(side=tk.LEFT, anchor=tk.N)
        box = ttk.Frame(src_frame)
        box.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.source_vars = {}
        for idx, s in enumerate(SOURCE_OPTIONS):
            v = tk.BooleanVar(value=True)
            self.source_vars[s] = v
            r, c = divmod(idx, 6)
            ttk.Checkbutton(box, text=s, variable=v).grid(
                row=r, column=c, sticky=tk.W, padx=4, pady=1)

        # 3. 输出与模式
        out = ttk.LabelFrame(self.root, text="输出设置", padding=8)
        out.pack(fill=tk.X, **pad)

        row5 = ttk.Frame(out)
        row5.pack(fill=tk.X, pady=2)
        ttk.Label(row5, text="保存路径:").pack(side=tk.LEFT)
        default_out = Path.cwd() / "output" / "owner_rent"
        self.path_var = tk.StringVar(value=str(default_out))
        ttk.Entry(row5, textvariable=self.path_var, width=56).pack(side=tk.LEFT, padx=6)
        ttk.Button(row5, text="选择…", command=self._select_path).pack(side=tk.LEFT)

        row6 = ttk.Frame(out)
        row6.pack(fill=tk.X, pady=2)
        self.headless_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(row6, text="无头模式（后台运行，不显示浏览器）",
                        variable=self.headless_var).pack(side=tk.LEFT)
        self.debug_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(row6, text="DEBUG 日志", variable=self.debug_var).pack(
            side=tk.LEFT, padx=(16, 0))

        # 4. 控制区
        ctrl = ttk.Frame(self.root)
        ctrl.pack(fill=tk.X, **pad)
        self.start_btn = ttk.Button(ctrl, text="开始生成台账", command=self._start)
        self.start_btn.pack(side=tk.LEFT, padx=4)
        self.stop_btn = ttk.Button(ctrl, text="停止", command=self._stop, state=tk.DISABLED)
        self.stop_btn.pack(side=tk.LEFT, padx=4)
        self.open_btn = ttk.Button(ctrl, text="打开输出目录", command=self._open_output,
                                   state=tk.DISABLED)
        self.open_btn.pack(side=tk.LEFT, padx=4)
        self.progress_var = tk.StringVar(value="就绪")
        ttk.Label(ctrl, textvariable=self.progress_var).pack(side=tk.LEFT, padx=12)

        # 5. 日志区
        log_frame = ttk.LabelFrame(self.root, text="运行日志", padding=4)
        log_frame.pack(fill=tk.BOTH, expand=True, **pad)
        self.log_text = scrolledtext.ScrolledText(log_frame, height=16, state=tk.DISABLED,
                                                  wrap=tk.WORD)
        self.log_text.pack(fill=tk.BOTH, expand=True)

        # 6. 状态栏
        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(self.root, textvariable=self.status_var, relief=tk.SUNKEN,
                  anchor=tk.W).pack(fill=tk.X, side=tk.BOTTOM)

    # ── 界面辅助 ──

    def _select_path(self) -> None:
        path = filedialog.askdirectory(title="选择保存路径")
        if path:
            self.path_var.set(path)

    def _open_output(self) -> None:
        target = self._last_output or Path(self.path_var.get().strip())
        try:
            os.startfile(str(target))  # type: ignore[attr-defined]
        except Exception as e:
            log_error("打开输出目录", e)
            messagebox.showerror("错误", f"无法打开目录: {e}")

    def _append_log(self, line: str) -> None:
        self.log_text.config(state=tk.NORMAL)
        self.log_text.insert(tk.END, line + "\n")
        self.log_text.see(tk.END)
        self.log_text.config(state=tk.DISABLED)

    def _set_running(self, running: bool) -> None:
        self._running = running
        self.start_btn.config(state=tk.DISABLED if running else tk.NORMAL)
        self.stop_btn.config(state=tk.NORMAL if running else tk.DISABLED)
        if not running:
            self.open_btn.config(state=tk.NORMAL)

    def _poll_queue(self) -> None:
        """轮询后台消息；单条消息异常不能中断 after 链。

        2026-12-06：验证码弹窗创建失败（grab_set 早于窗口可见等）曾让
        本方法的 after 链断掉，表现就是「验证码弹窗一直不出来、界面卡住」。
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
                pass

    def _handle_message(self, kind: str, payload) -> None:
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
            self._append_log(payload)
            messagebox.showerror("错误", payload)

    # ── 任务控制 ──

    def _start(self) -> None:
        if self._running:
            return
        username = self.username_var.get().strip()
        password = self.password_var.get()
        portal = self.portal_var.get().strip()
        fssc = self.fssc_var.get().strip()
        payee = self.payee_var.get().strip()
        if not username or not password:
            messagebox.showwarning("提示", "请填写用户名和密码")
            return
        if not portal or not fssc:
            messagebox.showwarning("提示", "请填写门户地址和 FSSC 地址")
            return
        if not payee:
            messagebox.showwarning("提示", "请填写租金收款方关键词")
            return
        if not (self.date_start_var.get().strip() or self.date_end_var.get().strip()):
            messagebox.showwarning("提示", "请填写日期起止（实际支付日期，留空=至今）")
            return
        selected_sources = [s for s, v in self.source_vars.items() if v.get()]
        if not selected_sources:
            messagebox.showwarning("提示", "请至少选择一种业务来源")
            return

        save_path = Path(self.path_var.get().strip() or "output/owner_rent")
        save_path.mkdir(parents=True, exist_ok=True)
        self._last_output = save_path

        job = {
            "username": username,
            "password": password,
            "portal": portal,
            "fssc": fssc,
            "payee": payee,
            "date_start": self.date_start_var.get().strip(),
            "date_end": self.date_end_var.get().strip(),
            "sources": selected_sources,
            "output_dir": save_path,
            "headless": self.headless_var.get(),
            "debug": self.debug_var.get(),
            "browsers_dir": _resolve_browsers_dir(),
        }
        self._msg_queue.put(("log", "开始生成业主租金台账…"))
        self._msg_queue.put(("status", "运行中"))
        self._set_running(True)
        self._stop_event.clear()
        threading.Thread(target=self._run_job, args=(job,), daemon=True).start()

    def _stop(self) -> None:
        if not self._running:
            return
        self._stop_event.set()
        self._cancel_captcha_dialog()
        self.status_var.set("正在停止…（等待当前步骤完成）")
        self._append_log("收到停止请求…")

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
        tmp_png = Path(tempfile.gettempdir()) / f"captcha_rent_{os.getpid()}.png"
        try:
            tmp_png.write_bytes(image_bytes)
        except Exception as e:
            log_error("保存验证码图片", e)
            return None
        result: dict = {"value": None}
        done = threading.Event()
        self._captcha_result = result
        self._captcha_done = done
        self._msg_queue.put(("captcha", str(tmp_png)))
        done.wait(timeout=180)
        self._captcha_result = None
        try:
            tmp_png.unlink(missing_ok=True)
        except Exception:
            pass
        return result["value"]

    def _cancel_captcha_dialog(self) -> None:
        """关闭验证码弹窗并唤醒工作线程（停止任务/窗口关闭时）。"""
        top = getattr(self, "_captcha_dialog", None)
        if top is not None:
            try:
                if top.winfo_exists():
                    top.destroy()
            except Exception:
                pass
            self._captcha_dialog = None
        if self._captcha_result is not None:
            self._captcha_result["value"] = None
        if self._captcha_done is not None:
            self._captcha_done.set()

    def _show_captcha_dialog(self, image_path: str) -> None:
        """主线程显示验证码弹窗：居中、置顶、确保可见后再 grab。"""
        top = tk.Toplevel(self.root)
        self._captcha_dialog = top
        top.title("请输入验证码")
        top.resizable(False, False)
        top.transient(self.root)
        finished = {"done": False}

        def finish(value) -> None:
            if finished["done"]:
                return
            finished["done"] = True
            if self._captcha_result is not None:
                self._captcha_result["value"] = value
            if self._captcha_done is not None:
                self._captcha_done.set()
            try:
                top.grab_release()
            except tk.TclError:
                pass
            try:
                if top.winfo_exists():
                    top.destroy()
            except Exception:
                pass
            if getattr(self, "_captcha_dialog", None) is top:
                self._captcha_dialog = None

        try:
            ttk.Label(top, text="请在下方输入图片中的验证码：").pack(pady=(12, 6))
            try:
                from PIL import Image, ImageTk
                img = Image.open(image_path).convert("RGB")
                w, h = img.size
                # 原图约 93×30，放大到 220 宽，否则几乎看不清
                scale = min(6.0, max(1.0, 220 / max(w, 1)))
                img = img.resize(
                    (max(1, int(w * scale)), max(1, int(h * scale))),
                    Image.LANCZOS,
                )
                photo = ImageTk.PhotoImage(img)
                lbl = ttk.Label(top, image=photo, relief=tk.SOLID, borderwidth=1)
                lbl.image = photo
                lbl.pack(pady=4)
            except Exception as e:
                log_error("显示验证码图片", e)
                ttk.Label(top, text="（无法显示验证码图片，请查看浏览器）").pack(pady=8)

            entry_var = tk.StringVar()
            entry = ttk.Entry(
                top, textvariable=entry_var, width=24,
                font=("Consolas", 16), justify=tk.CENTER,
            )
            entry.pack(pady=8)

            def on_submit() -> None:
                val = entry_var.get().strip()
                if not val:
                    messagebox.showwarning("提示", "请输入验证码", parent=top)
                    return
                finish(val)

            def on_cancel() -> None:
                finish(None)

            btn_frame = ttk.Frame(top)
            btn_frame.pack(pady=6)
            ttk.Button(btn_frame, text="确定", command=on_submit, width=10).pack(side=tk.LEFT, padx=6)
            ttk.Button(btn_frame, text="取消", command=on_cancel, width=10).pack(side=tk.LEFT, padx=6)
            entry.bind("<Return>", lambda _e: on_submit())
            top.protocol("WM_DELETE_WINDOW", on_cancel)
            top.after(180_000, on_cancel)

            top.update_idletasks()
            # 以主窗口为中心，避免出现在 +0+0 被主窗口/其他窗口挡住
            try:
                self.root.update_idletasks()
                rx, ry = self.root.winfo_rootx(), self.root.winfo_rooty()
                rw, rh = self.root.winfo_width(), self.root.winfo_height()
                w, h = 380, 260
                x = rx + (rw - w) // 2
                y = ry + (rh - h) // 2
                top.geometry(f"{w}x{h}+{x}+{y}")
            except tk.TclError:
                top.geometry("380x260")
            top.deiconify()
            top.attributes("-topmost", True)
            top.lift()
            top.focus_force()
            entry.focus_set()
            try:
                top.grab_set()
            except tk.TclError as e:
                log_error("验证码弹窗设置模态", e)
        except Exception as e:
            log_error("验证码弹窗创建失败", e)
            try:
                top.destroy()
            except Exception:
                pass
            self._captcha_dialog = None
            finish(None)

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

        debug_log_path = ""
        if job.get("debug"):
            from logger import enable_debug_logging
            debug_log_path = enable_debug_logging()
            self._log(f"DEBUG 日志已开启: {debug_log_path}")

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
            auth = AuthManager(bm, username=job["username"], password=job["password"],
                               captcha_handler=self._captcha_handler)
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
                    self._msg_queue.put(("error", nav.failure_message()))
                return
            if self._stop_event.is_set():
                self._msg_queue.put(("stopped", "任务已停止（导航完成后立即响应）"))
                return

            from owner_rent_ledger import OwnerRentLedger
            ledger = OwnerRentLedger(
                bm,
                payee=job["payee"],
                date_start=job["date_start"],
                date_end=job["date_end"],
                sources=job["sources"],
                output_dir=job["output_dir"],
                log_callback=self._log,
                stop_event=self._stop_event,
            )
            self._msg_queue.put(("progress", "查询付款池会计…"))
            report = await ledger.run()

            if self._stop_event.is_set():
                self._msg_queue.put(("stopped", "任务已停止，浏览器已关闭"))
                return

            if not report or not report.get("total_records"):
                self._msg_queue.put(("done",
                                     f"未查询到 {job['payee']} 的已付款记录。\n"
                                     f"输出目录: {job['output_dir']}"))
                return

            summary = (
                f"台账生成完成：{report['total_records']} 笔 / "
                f"¥{report['total_amount']:,.2f}\n"
                f"审批单合订: {report.get('merged_pages', 0)} 页"
                f"（附件合计 {report.get('attachment_total', 0)} 个，"
                f"审批日志 {report.get('approval_log_total', 0)} 条"
                f"{'，其中 ' + str(report.get('no_approval_log', 0)) + ' 笔平台无审批历史' if report.get('no_approval_log') else ''}）\n"
                f"归属周期未识别: {report['period_unresolved']} 条\n"
                f"台账: {report['ledger_xlsx']}\n"
                f"合订PDF: {report.get('merged_pdf', '')}"
            )
            self._msg_queue.put(("progress", f"完成 {report['completed']}/{report['total_records']}"))
            self._msg_queue.put(("done", summary))
        finally:
            if bm is not None:
                try:
                    await asyncio.wait_for(bm.close(), timeout=15)
                except asyncio.TimeoutError:
                    log_error("关闭浏览器超时", "15s 内未完成，跳过")
                except Exception as e:
                    log_error("关闭浏览器", e)
            if debug_log_path:
                from logger import disable_debug_logging
                disable_debug_logging()


def main() -> None:
    root = tk.Tk()
    OwnerRentGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
