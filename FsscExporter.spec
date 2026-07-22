# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files
from PyInstaller.utils.hooks import collect_all

datas = [('D:\\Documents\\AICode\\Trae\\zhaodaifei\\company_codes.json', '.')]
binaries = []
hiddenimports = ['playwright', 'playwright.async_api', 'playwright.sync_api', 'playwright._impl', 'playwright._impl._api_types', 'playwright._impl._browser', 'playwright._impl._browser_context', 'playwright._impl._page', 'playwright._impl._frame', 'playwright._impl._connection', 'playwright._impl._object_factory', 'PIL', 'PIL.Image', 'PIL.ImageOps', 'PIL.ImageFilter', 'pypdf', 'pypdf._reader', 'pypdf._writer', 'reportlab', 'reportlab.pdfgen', 'reportlab.pdfgen.canvas', 'reportlab.lib', 'reportlab.lib.pagesizes', 'openpyxl', 'openpyxl.styles', 'openpyxl.utils', 'openpyxl.worksheet', 'ddddocr', 'onnxruntime', 'onnxruntime.capi', 'requests', 'urllib3', 'certifi', 'charset_normalizer', 'dotenv', 'python_dotenv', 'aiohttp', 'json', 'hashlib', 're', 'asyncio', 'datetime', 'pathlib']
datas += collect_data_files('ddddocr')
tmp_ret = collect_all('playwright')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('ddddocr')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    ['D:\\Documents\\AICode\\Trae\\zhaodaifei\\fssc_exporter.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'unittest', 'test', 'pydoc', 'distutils', 'setuptools', 'pip', 'wheel', 'pkg_resources', 'matplotlib', 'numpy.core', 'scipy', 'pandas.tests', 'IPython', 'jupyter', 'notebook', 'PyQt5', 'PySide2', 'PySide6', 'wx', 'tk', 'tcl'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='FsscExporter',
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
