# -*- coding: utf-8 -*-
"""DEBUG 运行采集器 - debug_trace.py
==================================

为进项抵扣工具建立结构化问题采集机制：每次运行落一个
``output/input_vat_ledger_dev/run_YYYYmmdd_HHMMSS/`` 目录：

- ``trace.jsonl``：逐事件结构化记录（doc_start / 详情表 / 附件 / 解析结果 /
  判定 / 异常，含时间戳），可机读；
- ``dump/*.json``：单据级原始中间数据（详情表格、附件清单、解析字段），
  出问题时无需重跑即可复现；
- ``shots/*.png``：异常时页面截图（可选，需页面对象）；
- ``summary.json``：运行结束时的问题汇总（排除原因分布 / 缺字段发票 /
  解析失败文件 / 未识别附件）。

配套分析脚本 ``dev/analyze_debug.py`` 读取最近一次 run 目录输出问题清单。

设计原则：采集本身绝不抛异常（问题工具不能成为问题源）；dump 失败只记
一行事件。
"""

from __future__ import annotations

import json
import traceback
from datetime import datetime
from pathlib import Path


class DebugRun:
    """一次运行的 DEBUG 采集器。"""

    def __init__(self, base_dir: Path, enabled: bool = True,
                 run_label: str = "") -> None:
        self.enabled = bool(enabled)
        self.dir: Path | None = None
        self.dump_dir: Path | None = None
        self.shot_dir: Path | None = None
        self._trace_path: Path | None = None
        self.counters: dict[str, int] = {}
        if not self.enabled:
            return
        try:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            label = f"_{run_label}" if run_label else ""
            self.dir = Path(base_dir) / f"run_{stamp}{label}"
            self.dump_dir = self.dir / "dump"
            self.shot_dir = self.dir / "shots"
            self.dump_dir.mkdir(parents=True, exist_ok=True)
            self.shot_dir.mkdir(parents=True, exist_ok=True)
            self._trace_path = self.dir / "trace.jsonl"
            self.log("run_start", dir=str(self.dir))
        except Exception:
            self.enabled = False
            self.dir = None

    # ── 基础写入 ──

    def log(self, kind: str, **data) -> None:
        """追加一条事件（JSONL）。任何异常都吞掉，绝不影响主流程。"""
        if not self.enabled or self._trace_path is None:
            return
        try:
            self.counters[kind] = self.counters.get(kind, 0) + 1
            rec = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                   "kind": kind}
            rec.update(data)
            with open(self._trace_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        except Exception:
            pass

    def error(self, where: str, exc: BaseException | str,
              **data) -> None:
        """记录异常（含堆栈）。"""
        tb = ""
        if isinstance(exc, BaseException):
            tb = "".join(traceback.format_exception(
                type(exc), exc, exc.__traceback__))[-4000:]
            exc_text = f"{type(exc).__name__}: {exc}"
        else:
            exc_text = str(exc)
        self.log("error", where=where, error=exc_text, traceback=tb, **data)

    def dump(self, name: str, obj) -> None:
        """落盘中间数据 JSON（不含运行第一手敏感信息，仅业务字段）。"""
        if not self.enabled or self.dump_dir is None:
            return
        try:
            safe = "".join(ch if ch.isalnum() or ch in "._-" else "_"
                           for ch in str(name))[:120]
            path = self.dump_dir / f"{safe}.json"
            path.write_text(json.dumps(obj, ensure_ascii=False, indent=2,
                                       default=str), encoding="utf-8")
        except Exception:
            pass

    def write_text(self, name: str, text: str) -> None:
        if not self.enabled or self.dump_dir is None:
            return
        try:
            safe = "".join(ch if ch.isalnum() or ch in "._-" else "_"
                           for ch in str(name))[:120]
            (self.dump_dir / f"{safe}.txt").write_text(text or "",
                                                       encoding="utf-8")
        except Exception:
            pass

    async def screenshot(self, page, name: str) -> str:
        """页面截图（异常场景）。返回路径，失败返回空串。"""
        if not self.enabled or self.shot_dir is None or page is None:
            return ""
        try:
            safe = "".join(ch if ch.isalnum() or ch in "._-" else "_"
                           for ch in str(name))[:80]
            path = self.shot_dir / f"{safe}.png"
            await page.screenshot(path=str(path), full_page=False)
            return str(path)
        except Exception:
            return ""

    # ── 收尾 ──

    def close(self, summary: dict | None = None) -> None:
        if not self.enabled or self.dir is None:
            return
        try:
            payload = {"finished_at": datetime.now().strftime(
                "%Y-%m-%d %H:%M:%S"),
                "event_counters": dict(sorted(self.counters.items()))}
            if summary:
                payload["summary"] = summary
            (self.dir / "summary.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2, default=str),
                encoding="utf-8")
        except Exception:
            pass
