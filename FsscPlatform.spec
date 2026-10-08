# -*- mode: python ; coding: utf-8 -*-
"""FSSC 财务自动化平台 - PyInstaller onedir 打包配置

入口：run_platform.py（统一调度器，进程内调用各 stage）
输出：dist/FsscPlatform/ 目录（含 EXE + 依赖 + 数据文件）

打包命令：
  pyinstaller FsscPlatform.spec

打包后还需：
  1. 将 Playwright Chromium 浏览器复制到 dist/FsscPlatform/browsers/
     命令：python scripts/bundle_browser.py dist/FsscPlatform/browsers
  2. 将 .env 文件复制到 dist/FsscPlatform/（含加密后的凭据）
  3. 将 .secret.key 复制到 dist/FsscPlatform/（解密用）
"""
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_all

# PyInstaller 用 exec() 执行 spec，没有 __file__；SPECPATH 是其注入的 spec 所在目录
PROJECT = Path(SPECPATH)

# ── 数据文件 ──
datas = [
    (str(PROJECT / "platform.toml"), "."),
    (str(PROJECT / "company_codes.json"), "."),
    (str(PROJECT / "config" / "selectors.json"), "config"),
]

# 本机真实业务名称（local_business.json 不入库）：构建机上存在时一并打包，
# 缺失则运行时回退内置示例值（见 config.py 业务档案加载）。
_local_business = PROJECT / "local_business.json"
if _local_business.exists():
    datas.append((str(_local_business), "."))

# ── 二进制文件 ──
binaries = []

# ── 隐藏导入 ──
hiddenimports = [
    # 核心调度
    "run_platform",
    "config",
    "secrets_manager",
    "alert",
    # Stage 1: bip-match
    "bip_match_v2",
    # Stage 2: bip-print
    "bip_print_final",
    "bip_printer",
    "bip_printer.models",
    "bip_printer.constants",
    "bip_printer.utils",
    "bip_printer.navigation",
    "bip_printer.query",
    "bip_printer.printing",
    # Stage 3: receipts
    "match_and_verify",
    "ledger_reader",
    "match_engine",
    "receipt_cutter",
    # Stage 4: merge
    "merge_abc",
    "utils",
    "utils.pdf_utils",
    "utils.ledger_utils",
    "utils.voucher_utils",
    "utils.report_utils",
    # Stage 5: fix
    "fix_vouchers_and_receipts",
    # Stage 6: verify
    "verify_abc",
    # Stage 7: fssc (disabled by default but included for completeness)
    "main",
    "logger",
    "orchestrator",
    "browser_manager",
    "auth",
    "navigator",
    "filter",
    "data_extractor",
    "ledger_export",
    "reconciliation",
    "print_worker",
    "attachment_manager",
    "application_exporter",
    "pdf_merger",
    "status_tracker",
    "audit_log",
    "api_analyzer",
    "api_client",
    "worker_agent",
    "page_utils",
    "ui_selectors",
    "print_detail",
    "gen_combined_payment_ledger",
    # 第三方关键模块（PyInstaller 可能遗漏）
    "playwright",
    "playwright.async_api",
    "playwright.sync_api",
    "playwright._impl",
    "playwright._impl._api_types",
    "playwright._impl._browser",
    "playwright._impl._browser_context",
    "playwright._impl._page",
    "playwright._impl._frame",
    "playwright._impl._connection",
    "playwright._impl._object_factory",
    "PIL",
    "PIL.Image",
    "PIL.ImageOps",
    "PIL.ImageFilter",
    "pypdf",
    "pypdf._reader",
    "pypdf._writer",
    "reportlab",
    "reportlab.pdfgen",
    "reportlab.pdfgen.canvas",
    "reportlab.lib",
    "reportlab.lib.pagesizes",
    "openpyxl",
    "openpyxl.styles",
    "openpyxl.utils",
    "openpyxl.worksheet",
    "ddddocr",
    "onnxruntime",
    "onnxruntime.capi",
    "requests",
    "urllib3",
    "certifi",
    "charset_normalizer",
    "dotenv",
    "aiohttp",
    "cryptography",
    "cryptography.fernet",
    "cryptography.hazmat",
    "cryptography.hazmat.primitives",
    "cryptography.hazmat.primitives.ciphers",
    "cryptography.hazmat.backends",
    "cryptography.hazmat.backends.openssl",
    "pandas",
    "pandas.core",
    "pandas.core.arrays",
    "numpy",
    "numpy.core",
    "numpy.core._methods",
    "numpy.lib",
    "numpy.lib.format",
    "fitz",
    "tomllib",
]

# 收集 playwright 和 ddddocr 的数据文件与二进制
datas += collect_data_files("ddddocr")
tmp_ret = collect_all("playwright")
datas += tmp_ret[0]
binaries += tmp_ret[1]
hiddenimports += tmp_ret[2]
tmp_ret = collect_all("ddddocr")
datas += tmp_ret[0]
binaries += tmp_ret[1]
hiddenimports += tmp_ret[2]

# ── Analysis ──
a = Analysis(
    [str(PROJECT / "run_platform.py")],
    pathex=[str(PROJECT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "unittest",
        "test",
        "pydoc",
        "distutils",
        "setuptools",
        "pip",
        "wheel",
        "pkg_resources",
        "matplotlib",
        "scipy",
        "pandas.tests",
        "IPython",
        "jupyter",
        "notebook",
        "PyQt5",
        "PySide2",
        "PySide6",
        "wx",
        "tk",
        "tcl",
        # 精简传递依赖（项目无直接引用，可省 ~187MB）
        "pyarrow",
        "llvmlite",
        "numba",
        # 排除全局环境中无关的大依赖（非项目所需）
        "jieba",
        "weasyprint",
        "smartmoneyconcepts",
        "smart_open",
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="FsscPlatform",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

# ── onedir 输出 ──
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="FsscPlatform",
)
