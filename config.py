import os
import sys
from datetime import datetime
from pathlib import Path
from dotenv import load_dotenv

# ── PyInstaller 兼容：区分运行时目录与打包数据目录 ──
# BASE_DIR = EXE 所在目录（运行时：.env, output/, browsers/）
# DATA_DIR = 打包数据目录（PyInstaller 6.x 的 _internal/，含 company_codes.json 等）
if getattr(sys, 'frozen', False):
    _EXE_DIR = Path(sys.executable).resolve().parent
    _DATA_DIR = Path(getattr(sys, '_MEIPASS', _EXE_DIR))
else:
    _EXE_DIR = Path(__file__).resolve().parent
    _DATA_DIR = _EXE_DIR

# 从 EXE 所在目录加载 .env（唯一凭据来源）
_env_path = _EXE_DIR / ".env"
if _env_path.exists():
    load_dotenv(_env_path, override=True)

# 注：历史上还会从 CWD 二次加载 .env 且 override=True——在非预期工作
# 目录启动时会静默覆盖凭据/地址（安全隐患），已移除。如需多环境配置，
# 请显式设置 ENV_FILE 环境变量指向目标 .env。
_env_override = os.getenv("ENV_FILE", "").strip()
if _env_override:
    _alt = Path(_env_override)
    if _alt.exists() and _alt.resolve() != _env_path.resolve():
        load_dotenv(_alt, override=True)

BASE_DIR = _EXE_DIR
DATA_DIR = _DATA_DIR

# --- 程序版本（GUI 标题栏显示；与 SPEC.md / 当前进度.md 的版本号保持同步）---
APP_VERSION = "v3.9"

# --- 门户与 FSSC 地址（必须在 .env 中配置实际域名） ---
PORTAL_URL = os.getenv("PORTAL_URL", "")
FSSC_BASE_URL = os.getenv("FSSC_BASE_URL", "")
FSSC_URL = FSSC_BASE_URL  # 兼容旧代码
FSSC_LOGIN_URL = f"{FSSC_BASE_URL}/login"

# --- 登录凭据（支持 ENC: 加密格式，透明解密）---
from secrets_manager import decrypt_env
USERNAME = decrypt_env("USERNAME", "")
PASSWORD = decrypt_env("PASSWORD", "")

# --- 数据查询日期范围 ---
DATE_START = os.getenv("DATE_START", "2026-01-01")
DATE_END = os.getenv("DATE_END", "")  # 空字符串表示不设置截止日期

# --- 业务来源 ---
_raw_sources = os.getenv("BUSINESS_SOURCES", "差旅报销单,业务招待报销单,合同付款单,合同分摊付款单,付款单")
BUSINESS_SOURCES = [s.strip() for s in _raw_sources.split(",") if s.strip()]

# --- 目录配置 ---
OUTPUT_DIR = Path(os.getenv("OUTPUT_DIR", str(BASE_DIR / "output")))
DOWNLOAD_DIR = Path(os.getenv("DOWNLOAD_DIR", str(BASE_DIR / "downloads")))
LOG_DIR = Path(os.getenv("LOG_DIR", str(BASE_DIR / "logs")))
PAYMENT_ACCOUNT_DIR = Path(os.getenv("PAYMENT_ACCOUNT_DIR", str(BASE_DIR / "paymentAccount")))
BIP_PDF_DIR = OUTPUT_DIR / "bip_voucher_pdfs"
V2_MATCH_FILE = OUTPUT_DIR / "bip_voucher_match_v2.json"
PLATFORM_STATE_FILE = OUTPUT_DIR / ".platform_state.json"  # 断点续跑进度状态
RECEIPT_DIR = OUTPUT_DIR / "BankReceipt"                     # 银行回单PDF目录
TMP_EXTRACT_DIR = RECEIPT_DIR / "_tmp_extract"               # 平安银行回单临时提取目录
MATCH_DIR = OUTPUT_DIR / "BankReceiptMatch"                  # 回单匹配输出目录
RECORDS_DIR = OUTPUT_DIR / "records"                         # 台账附件+凭证归档目录
SPLIT_DIR = OUTPUT_DIR / "bip_voucher_split"                 # BIP凭证裁切后单页PDF目录

# --- 并发与性能 ---
MAX_CONCURRENT_AGENTS = int(os.getenv("MAX_CONCURRENT_AGENTS", "3"))
MAX_PAGES_LIMIT = int(os.getenv("MAX_PAGES_LIMIT", "520"))  # 分页提取最大页数
DOWNLOAD_TIMEOUT_MS = int(os.getenv("DOWNLOAD_TIMEOUT_MS", "60000"))  # 文件下载超时（毫秒）
DEFAULT_TIMEOUT_MS = int(os.getenv("DEFAULT_TIMEOUT_MS", "30000"))  # 页面操作默认超时（毫秒）
VIEWPORT_WIDTH = int(os.getenv("VIEWPORT_WIDTH", "1920"))
VIEWPORT_HEIGHT = int(os.getenv("VIEWPORT_HEIGHT", "1080"))

# --- UI 操作等待时间（秒）—— 集中管理避免散落的魔法数字 ---
UI_MICRO_WAIT   = float(os.getenv("UI_MICRO_WAIT", "0.1"))    # 微等待：清空输入框后
UI_INPUT_WAIT   = float(os.getenv("UI_INPUT_WAIT", "0.2"))    # 输入等待：填充值后
UI_CLICK_WAIT   = float(os.getenv("UI_CLICK_WAIT", "0.3"))    # 点击等待：滚动定位后
UI_RENDER_WAIT  = float(os.getenv("UI_RENDER_WAIT", "0.5"))   # 渲染等待：UI变化后
UI_SHORT_WAIT = float(os.getenv("UI_SHORT_WAIT", "1"))         # 短等待（点击后动画）
UI_PAGE_LOAD_WAIT = float(os.getenv("UI_PAGE_LOAD_WAIT", "3")) # 页面加载等待
UI_MODAL_WAIT = float(os.getenv("UI_MODAL_WAIT", "5"))        # 弹窗加载等待
UI_SEARCH_WAIT = float(os.getenv("UI_SEARCH_WAIT", "5"))      # 搜索结果渲染等待
UI_DOWNLOAD_SETTLE = float(os.getenv("UI_DOWNLOAD_SETTLE", "8"))  # 下载完成等待

# --- Playwright 超时（毫秒）—— 集中管理避免散落的魔法数字 ---
UI_PROBE_TIMEOUT_MS = int(os.getenv("UI_PROBE_TIMEOUT_MS", "1000"))    # 元素探测（快速失败）
UI_QUICK_TIMEOUT_MS = int(os.getenv("UI_QUICK_TIMEOUT_MS", "2000"))    # 元素可见性快速检查
UI_CLICK_TIMEOUT_MS = int(os.getenv("UI_CLICK_TIMEOUT_MS", "3000"))     # 点击/选择等待
UI_ELEMENT_TIMEOUT_MS = int(os.getenv("UI_ELEMENT_TIMEOUT_MS", "5000")) # 元素等待
UI_SCREENSHOT_TIMEOUT_MS = int(os.getenv("UI_SCREENSHOT_TIMEOUT_MS", "15000")) # 截图超时
UI_LOAD_TIMEOUT_MS = int(os.getenv("UI_LOAD_TIMEOUT_MS", "20000"))      # 页面加载超时

# --- FSSC 导航链路重试（网络超时/断连时自动退避重试，避免单次抖动导致整单失败）---
FSSC_NAV_RETRY_ATTEMPTS = int(os.getenv("FSSC_NAV_RETRY_ATTEMPTS", "3"))      # 打开 FSSC 最大尝试次数
FSSC_NAV_RETRY_BASE_WAIT = float(os.getenv("FSSC_NAV_RETRY_BASE_WAIT", "3"))  # 退避基数（秒），按 3/6/12 递增
FSSC_PREFLIGHT_TIMEOUT = float(os.getenv("FSSC_PREFLIGHT_TIMEOUT", "5"))      # TCP 预检超时（秒）

# --- PDF 与打印 ---
PDF_PRINTER = os.getenv("PDF_PRINTER", "Microsoft Print to PDF")

# --- 对账 ---
RECONCILIATION_THRESHOLD = float(os.getenv("RECONCILIATION_THRESHOLD", "95.0"))  # 对账匹配率阈值(%)

# --- 告警 ---
WECHAT_WEBHOOK_URL = os.getenv("WECHAT_WEBHOOK_URL", "")

# --- API 客户端 ---
API_TIMEOUT_SECONDS = int(os.getenv("API_TIMEOUT_SECONDS", "30"))  # 单次请求超时
API_MAX_RETRIES = int(os.getenv("API_MAX_RETRIES", "3"))  # 最大重试次数（0=不重试）
API_RETRY_BASE_DELAY = float(os.getenv("API_RETRY_BASE_DELAY", "1.0"))  # 重试基础退避（秒）
API_BATCH_CONCURRENCY = int(os.getenv("API_BATCH_CONCURRENCY", "5"))  # 批量下载并发数

# --- 对账 ---
AMOUNT_TOLERANCE = float(os.getenv("AMOUNT_TOLERANCE", "0.01"))  # 对账金额容差（精确匹配口径）

# 凭证金额验证容差（宽松口径，2026-10-01 收敛自 voucher_cutter/voucher_linker 的类属性）。
# 语义区别：AMOUNT_TOLERANCE 用于回单↔台账的"分钱级"对账；本常量用于凭证 PDF 上
# OCR 识别金额与台账的"验证性"比对，OCR 误差大故放宽到 1 元。两处 voucher_* 模块
# 统一引用此常量，不再各自硬编码。
VOUCHER_AMOUNT_TOLERANCE = float(os.getenv("VOUCHER_AMOUNT_TOLERANCE", "1.0"))

# --- 性能与日志 ---
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
FILE_LOG_LEVEL = os.getenv("FILE_LOG_LEVEL", "DEBUG").upper()
PERFORMANCE_TRACKING = os.getenv("PERFORMANCE_TRACKING", "0") == "1"


def log_operation_safe(operation: str, detail: str = "") -> None:
    """config 模块内的简单日志输出，避免循环导入 logger。"""
    import sys
    print(f"[CONFIG] {operation} | {detail}", file=sys.stderr)


# --- 公司代码映射 ---
COMPANY_CODE_MAP_FILE = DATA_DIR / "company_codes.json"

# ══════════════════════════════════════════════════════════════════════
#  业务档案（公司 / 账簿 / 关键词 / 公司代码）
#  ──────────────────────────────────────────────────────────────────
#  仓库内只保留脱敏示例值；本机真实业务名称放 local_business.json
#  （.gitignore 排除，不入库）。加载顺序：
#    1. 环境变量 FSSC_BUSINESS_EXAMPLE=1 → 强制示例值（单元测试用）
#    2. local_business.json（模块同目录 / EXE 同级 / 当前工作目录）
#    3. 内置示例值
# ══════════════════════════════════════════════════════════════════════
_EXAMPLE_BUSINESS: dict = {
    "company_full": "示例商业管理有限公司",
    "company_short": "示例",
    "company_prefix": "示例",
    "owner_payee": "某业主",
    "buyer_keywords": ["示例", "某物业"],
    "own_taxids": ["9100000000000000QB"],
    "yunnan_keywords": [
        "云南", "示例", "曲靖", "昆明", "大理", "丽江", "版纳", "保山",
        "昭通", "玉溪", "普洱", "临沧", "文山", "红河", "德宏", "楚雄",
        "迪庆", "怒江", "西双版纳",
    ],
    "books": [
        ["金湾广场项目", "金湾"],
        ["茶溪商业街项目", "茶溪"],
        ["示例商业管理有限公司", "示例"],
        ["园洲商务中心项目", "园洲"],
    ],
    "code_to_short": {"90001": "金湾", "90002": "茶溪", "90000": "示例", "90003": "园洲"},
    "project_to_short": {
        "金湾": "金湾", "茶溪": "茶溪", "示例商业": "示例",
        "示例综合项目": "示例", "园洲": "园洲",
    },
    "company_code_map": {
        "90001": "金湾", "90002": "茶溪", "90003": "园洲", "90000": "示例综合项目",
    },
    "project_names": ["示例综合项目", "茶溪", "金湾", "园洲"],
    "project_keywords": [
        ["示例综合项目", ["示例综合项目"]],
        ["茶溪", ["茶溪"]],
        ["金湾", ["金湾"]],
        ["园洲", ["园洲"]],
    ],
    "project_options": [
        ["示例商业管理（90000）", "90000"],
        ["茶溪（90002）", "90002"],
        ["园洲（90003）", "90003"],
        ["金湾（90001）", "90001"],
    ],
}


def _business_profile_candidates() -> list[Path]:
    """local_business.json 候选位置（模块目录 / EXE 同级 / 当前目录）。"""
    here = Path(__file__).resolve().parent
    cands = [here / "local_business.json"]
    if getattr(sys, "frozen", False):
        cands.append(Path(sys.executable).resolve().parent / "local_business.json")
    cands.append(Path.cwd() / "local_business.json")
    out: list[Path] = []
    for c in cands:
        if c not in out:
            out.append(c)
    return out


def _load_business_profile() -> tuple[dict, bool]:
    """加载业务档案，返回 (档案字典, 是否示例模式)。"""
    if os.getenv("FSSC_BUSINESS_EXAMPLE", "").strip().lower() in ("1", "true", "yes"):
        return dict(_EXAMPLE_BUSINESS), True
    import json
    for f in _business_profile_candidates():
        try:
            if f.exists():
                data = json.loads(f.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    merged = dict(_EXAMPLE_BUSINESS)
                    merged.update(data)
                    log_operation_safe("加载业务档案", f"从 {f} 加载真实业务名称")
                    return merged, False
        except Exception as e:
            log_operation_safe("加载业务档案", f"{f} 读取失败，继续: {e}")
    return dict(_EXAMPLE_BUSINESS), True


BUSINESS_PROFILE, BUSINESS_IS_EXAMPLE = _load_business_profile()


def _load_company_code_map() -> dict[str, str]:
    """公司代码映射：优先业务档案，其次 company_codes.json，最后示例值。"""
    profile_map = BUSINESS_PROFILE.get("company_code_map")
    if profile_map:
        return dict(profile_map)
    if COMPANY_CODE_MAP_FILE.exists():
        try:
            import json
            with open(COMPANY_CODE_MAP_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                log_operation_safe("加载公司代码映射", f"从 {COMPANY_CODE_MAP_FILE} 加载 {len(data)} 条映射")
                return data
        except Exception as e:
            log_operation_safe("加载公司代码映射", f"文件读取失败，使用示例映射: {e}")
    return dict(_EXAMPLE_BUSINESS["company_code_map"])


# --- 云南项目过滤 ---
YUNNAN_KEYWORDS: list[str] = list(BUSINESS_PROFILE["yunnan_keywords"])

# --- 账簿 / 公司 / 关键词映射（单一数据源：业务档案）---
# 公司全称/简称/前缀、业主收款方关键词、本方购方关键词
COMPANY_FULL_NAME: str = BUSINESS_PROFILE["company_full"]
COMPANY_SHORT: str = BUSINESS_PROFILE["company_short"]
COMPANY_PREFIX: str = BUSINESS_PROFILE["company_prefix"]
OWNER_PAYEE: str = BUSINESS_PROFILE["owner_payee"]
BUYER_KEYWORDS: tuple[str, ...] = tuple(BUSINESS_PROFILE["buyer_keywords"])
# 本方（购方）纳税人识别号集合：命中即判本方主体，用于「进项/销项」方向判定
# （销售方命中 = 销项发票，不得进进项抵扣台账）
OWN_TAXIDS: tuple[str, ...] = tuple(BUSINESS_PROFILE.get("own_taxids") or ())
# 全部账簿列表（全称, 简称）按顺序排列
BOOKS: list[tuple[str, str]] = [tuple(x) for x in BUSINESS_PROFILE["books"]]
# 账簿全称 → 简称 / 简称 → 全称
BOOK_FULL_TO_SHORT: dict[str, str] = {f: s for f, s in BOOKS}
BOOK_SHORT_TO_FULL: dict[str, str] = {s: f for f, s in BOOKS}
# 公司代码 → 简称
CODE_TO_BOOK_SHORT: dict[str, str] = dict(BUSINESS_PROFILE["code_to_short"])
# 项目关键词 → 简称（用于从台账项目名匹配账簿）
PROJECT_TO_BOOK_SHORT: dict[str, str] = dict(BUSINESS_PROFILE["project_to_short"])
# 项目名（发票补录等项目归属识别）
PROJECT_NAMES: tuple[str, ...] = tuple(BUSINESS_PROFILE["project_names"])
PROJECT_KEYWORDS: list[tuple[str, list[str]]] = [
    (n, list(k)) for n, k in BUSINESS_PROFILE["project_keywords"]
]
# 下载工具项目下拉选项（中文展示, 公司代码）
PROJECT_OPTIONS: list[tuple[str, str]] = [tuple(x) for x in BUSINESS_PROFILE["project_options"]]


def is_yunnan_record(record: dict) -> bool:
    """判断记录是否属于云南项目。

    通过检查所有文本字段是否包含云南相关关键词来判断。
    同时也检查公司代码是否映射为云南项目。

    Args:
        record: 记录字典。

    Returns:
        是否属于云南项目。
    """
    # 优先检查公司代码是否映射为云南项目
    company_code = str(record.get("company_code", "")).strip()
    project_name = COMPANY_CODE_MAP.get(company_code, "")
    if project_name:
        for kw in YUNNAN_KEYWORDS:
            if kw in project_name:
                return True

    # 检查所有文本字段是否包含云南关键词
    for value in record.values():
        text = str(value).lower() if value else ""
        for kw in YUNNAN_KEYWORDS:
            if kw.lower() in text:
                return True
    return False


COMPANY_CODE_MAP: dict[str, str] = _load_company_code_map()


def ensure_directories() -> None:
    for d in [OUTPUT_DIR, DOWNLOAD_DIR, LOG_DIR]:
        d.mkdir(parents=True, exist_ok=True)


def validate_config() -> None:
    """校验配置项完整性与格式，返回错误列表。"""
    errors: list[str] = []

    # 必填项检查
    missing = []
    if not USERNAME:
        missing.append("USERNAME")
    if not PASSWORD:
        missing.append("PASSWORD")
    if not PORTAL_URL:
        missing.append("PORTAL_URL")
    if missing:
        errors.append(
            f"缺少必要的环境变量: {', '.join(missing)}。"
            f"请在 .env 文件或环境变量中设置这些值。"
        )

    # 日期格式验证
    if DATE_START:
        try:
            datetime.strptime(DATE_START, "%Y-%m-%d")
        except ValueError:
            errors.append(f"DATE_START 格式错误: {DATE_START}，应为 YYYY-MM-DD")
    if DATE_END:
        try:
            datetime.strptime(DATE_END, "%Y-%m-%d")
        except ValueError:
            errors.append(f"DATE_END 格式错误: {DATE_END}，应为 YYYY-MM-DD")

    # 并发数范围验证
    if not (1 <= MAX_CONCURRENT_AGENTS <= 10):
        errors.append(f"MAX_CONCURRENT_AGENTS 应在 1-10 之间，当前: {MAX_CONCURRENT_AGENTS}")

    # URL 格式验证
    for url_name in ["PORTAL_URL", "FSSC_BASE_URL"]:
        url = globals()[url_name]
        if url and not url.startswith(("http://", "https://")):
            errors.append(f"{url_name} 应为有效URL: {url}")

    if errors:
        raise EnvironmentError("\n".join(errors))


# 注意：ensure_directories() 不再在模块导入时调用（避免 import 副作用），
# 改由主入口（main.py / run_platform.py）在启动时显式调用。
