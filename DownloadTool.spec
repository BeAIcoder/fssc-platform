# -*- mode: python ; coding: utf-8 -*-
"""待付池会计付款单下载工具 - PyInstaller 单文件(onefile)打包配置

打包命令：
  pyinstaller DownloadTool.spec
  或一键脚本：python scripts/build_download_tool.py

输出：
  dist/付款单下载工具/付款单下载工具.exe   （单文件 exe，代码+依赖内嵌）
  dist/付款单下载工具/browsers/            （Playwright Chromium，外置）

注意：
  - 必须保留 tkinter（本 spec 未排除）
  - playwright / ddddocr 使用 collect_all 收集数据与二进制
"""
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_all

# PyInstaller 用 exec() 执行 spec，没有 __file__；SPECPATH 是其注入的 spec 所在目录
PROJECT = Path(SPECPATH)

# ── 数据文件 ──
datas = [
    (str(PROJECT / "company_codes.json"), "."),
]

# 本机真实业务名称（local_business.json 不入库）：构建机上存在时一并打包，
# 缺失则运行时回退内置示例值（见 config.py 业务档案加载）。
_local_business = PROJECT / "local_business.json"
if _local_business.exists():
    datas.append((str(_local_business), "."))

# ── 二进制文件 ──
binaries = []
hiddenimports = []

# ── playwright / fitz / pypdf / cryptography / PIL 完整收集 ──
# 说明：GUI 下载工具使用验证码手动输入（captcha_handler），不依赖 ddddocr OCR，
# 故不收集 ddddocr（~85MB）；pandas/numpy/matplotlib 在主流程 bip/merge 用，
# 下载链路不用，故排除。
for pkg in ("playwright", "fitz", "pypdf", "cryptography", "PIL"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

hiddenimports += [
    # GUI 入口
    "download_tool_gui",
    # 下载内核
    "download_payments",
    "batch_export_v5",
    "browser_manager",
    "auth",
    "navigator",
    "filter",
    "data_extractor",
    "ui_selectors",
    "page_utils",
    "config",
    "secrets_manager",
    "logger",
    "alert",
    # utils
    "utils",
    "utils.pdf_utils",
    "utils.ledger_utils",
    "utils.voucher_utils",
    "utils.text_utils",
    "utils.report_utils",
    "utils.page_classify",
    "utils.bank_parsers",
    # 间接依赖
    "print_detail",
    "print_worker",
    "attachment_manager",
    "application_exporter",
    "pdf_merger",
    # 银行回单匹配
    "receipt_matcher",
    "receipt_cutter",
    "openpyxl",
    # 发票补录单下载（独立查询页链路）
    "invoice_supplement",
    # Word 附件转 PDF（utils.pdf_utils 的 COM 回退）
    "win32com",
    "win32com.client",
    "win32com.client.dynamic",
    "win32com.client.gencache",
    "pythoncom",
    "pywintypes",
]

# ── 排除与收集例外 ──
excludes = [
    "tkinter.test",
    "pytest",
    "unittest",
    "matplotlib",
    "numpy",
    "pandas",
]

a = Analysis(
    [str(PROJECT / "download_tool_gui.py")],
    pathex=[str(PROJECT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="付款单下载工具",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,        # 窗口应用（GUI），不显示控制台
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,
)
