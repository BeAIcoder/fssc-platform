# -*- mode: python ; coding: utf-8 -*-
"""进项抵扣对账工具 - PyInstaller 单文件(onefile)打包配置

打包命令：
  pyinstaller InputVatTool.spec
  或一键脚本：python scripts/build_input_vat_tool.py

输出：
  dist/进项抵扣对账工具/进项抵扣对账工具.exe   （单文件 exe，代码+依赖内嵌）
  dist/进项抵扣对账工具/browsers/               （Playwright Chromium，外置）
  dist/进项抵扣对账工具/.env                    （登录凭据取自项目 .env ENC: 值 + 门户/FSSC 地址）

注意：
  - 必须保留 tkinter（本 spec 未排除）
  - playwright / fitz / pypdf / cryptography / PIL / openpyxl 完整收集
  - ddddocr 排除（GUI 验证码走手动弹窗）
"""
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_all

# PyInstaller 用 exec() 执行 spec，没有 __file__；SPECPATH 是其注入的 spec 所在目录
PROJECT = Path(SPECPATH)

datas = [
    (str(PROJECT / "company_codes.json"), "."),
]

# 本机真实业务名称（local_business.json 不入库）：构建机上存在时一并打包，
# 缺失则运行时回退内置示例值（见 config.py 业务档案加载）。
_local_business = PROJECT / "local_business.json"
if _local_business.exists():
    datas.append((str(_local_business), "."))

binaries = []
hiddenimports = []

for pkg in ("playwright", "fitz", "pypdf", "cryptography", "PIL", "openpyxl"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

hiddenimports += [
    # GUI 入口与内核
    "input_vat_gui",
    "input_vat_ledger",
    "invoice_pdf_parser",
    "debug_trace",
    # 复用的下载内核（input_vat_ledger 依赖链）
    "invoice_supplement",
    "owner_rent_ledger",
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
    "utils.text_utils",
    # Word 附件转 PDF（utils.pdf_utils 的 COM 回退）
    "win32com",
    "win32com.client",
    "win32com.client.dynamic",
    "win32com.client.gencache",
    "pythoncom",
    "pywintypes",
]

excludes = [
    "tkinter.test",
    "pytest",
    "unittest",
    "matplotlib",
    "numpy",
    "pandas",
    "ddddocr",
]

a = Analysis(
    [str(PROJECT / "input_vat_gui.py")],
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
    name="进项抵扣对账工具",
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
