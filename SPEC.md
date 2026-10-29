# FSSC 财务共享平台自动化系统 — SPEC

> **更新日期**: 2026-09-18
> **版本**: v3.8（全面代码审查修复版：P0×4/P1×10/P2×7，详见 `代码审查报告_2026-09-18.md` 与 `当前进度.md`）

---

## 1. 项目定位

**企业财务共享平台（FSSC）+ BIP凭证 + 银行回单三系统联动自动化系统**。通过浏览器自动化（Playwright）驱动FSSC平台和BIP财务云，完成数据提取、PDF批量导出、台账生成、银行回单匹配核对、凭证打印、三系统PDF合并等全流程财务自动化。

**一条命令跑通全流程**: `python run_platform.py --stage all`

---

## 2. 核心功能

| # | 功能 | 描述 |
|---|------|------|
| 1 | **数据提取** | 登录 FSSC 付款池会计页面，按日期范围和业务来源筛选，分页提取 30+ 字段的记录 |
| 2 | **PDF 批量导出** | 逐条记录：打印审批表 → 下载附件/发票 → 导出申请单 → 合并为单个 PDF |
| 3 | **台账生成** | 按业务来源生成美化的 Excel 付款台账（含小计、合计、格式美化），同步至 paymentAccount/ |
| 4 | **银行回单匹配** | 回单 PDF 精准切分 → 5 维度加权匹配 → 核对 → 分类输出 verified/unmatched |
| 5 | **对账** | 台账记录 vs 页面记录自动比对，生成匹配率报告 |
| 6 | **BIP凭证导出** | 被动API监听器捕获搜索API响应数据，直接API调用获取完整凭证列表 |
| 7 | **BIP凭证匹配** | V2 4级递进匹配(凭证号+金额→金额修正→摘要消歧→拆单)+跨期间搜索 |
| 8 | **BIP凭证打印** | 用友YonBIP自动登录→账簿切换→凭证搜索→PDF打印→断点续打 |
| 9 | **ABC三系统联动合并** | 以台账为引导（含全部5种业务来源），合并凭证(B)+回单/付款单/附件/审批(A+C)为6级排序PDF |
| 10 | **补凭证+回单去重** | 为项目合并PDF补入BIP凭证首页，平安/建行回单去重，中行回单按金额筛选 |
| 11 | **一对一核实** | 逐条验证合并PDF的金额/收款人/单据编号/页面顺序，输出核对台账 |
| 12 | **付款单+审批附件下载** | 独立按需下载指定项目自某日起的付款记录，按 **实际支付日期起止** 筛选（与付款池查询一致），按 `项目-标题` 组织每条一个PDF，**不含银行回单**；差旅/招待申请单放首页（正确URL），合并前按 **PDF页指纹** 去重（防审批流程首尾重复） |
| 13 | **泛用下载小工具** | `download_tool_gui.py` tkinter 全中文 GUI（待付池会计付款单下载工具）：手动用户名/密码、**验证码图片弹窗手动输入**、项目/单据类型多选、实际支付日期起止、保存路径、无头模式；**瘦身 exe + 整合浏览器**（离线可用，browsers/ 缺失时经国内镜像兜底下载）；图片转 PDF **横竖排自适应**（横版图片用横版 A4，不再压成竖排） |
| 14 | **下载记录回单匹配** | `receipt_matcher.py`：下载报告.json vs 银行回单 PDF（ReceiptCutter 自动切分），要求**金额一致（≤0.01元）+ 付款人身份一致**（**账号优先**：完整一致；尾8位兜底仅限两侧长度不同的截断/补零场景，等长不同串一律判不同账户（v3.8 收紧防尾号碰撞串户）；可解决项目户名别名；账号缺失回退户名归一化互相包含）；**跨文件按回单号去重**（银行多份导出同批交易）；**薪酬付款单分组求和**（类别+批次分组，组总额与回单匹配，组内任一账号/户名一致即通过）；发票补录单标记无需匹配；**内部划转一收一付消歧**（镜像回单按付款账号+收款账号+金额归并，账号归属校验）；回单占用管理防串用；输出红黄绿分级 xlsx 报告（含账号比对列+备注列）+ 命中回单切片；GUI 内置「银行回单匹配」面板；**「匹配+合并」**：一致记录的回单切片与付款单 PDF 按付款单号合并（付款单在前回单附后，发票补录单不合并）；旧版报告兼容（金额从文件名兜底 + 金额唯一命中降级）；8 月实测：49 条一致 33 + 无需匹配 16 = 全部闭环（需复核 0） |
| 15 | **凭据加密** | `.env` 敏感字段（USERNAME/PASSWORD/BIP_USERNAME/BIP_PASSWORD）Fernet 加密为 `ENC:<token>`，密钥 `.secret.key` 随交付物携带（不绑机器），运行时透明解密（`encrypt_credentials.py` 一键加密） |
| 16 | **发票补录单下载** | `invoice_supplement.py`（v3.7）：独立菜单「发票补录→发票补录单查询」筛**单据状态=审批通过**，`viewDocDetail("AP08", id)` 打开详情，审批表+附件合并；单据编号前缀=公司代码自动映射项目（支持白名单/账号权限全量两种模式）；日期范围按**制单日期**过滤（字段自适应识别）；实测 17 条审批通过、3 条端到端通过 |
| 17 | **业主租金台账及付款单审批** | 分支 `feature/owner-rent-ledger`：`owner_rent_ledger.py` 内核 + `owner_rent_gui.py` tkinter GUI（「业主租金台账及付款单审批工具」）。付款池会计按业务来源逐项查询，**实际支付日期 2018-01-01 起至今**，本地按**付款对象名称包含收款方关键词**（默认「某业主」）筛出「已审批完且已付款」记录（实际支付日期非空、非作废/驳回）；逐条产出**付款流程审批单合订件**（对齐主流程合同付款单链路：`common_print_approval_history` 打印审批表【等待审批日志表格渲染后再出 PDF】+ 下载详情页附件（发票/合同/补充协议）→ 页指纹去重+发票内容去重 → 「审批表→发票→其他附件→立项合同」排序合并，原子写）并从正文解析**付款费用归属周期**（多标签正则+显式期间兜底，解析不到记「未识别」）；审批日志条数/附件数写入台账报告（平台 `getCommentsById` 对部分历史单据无审批历史，空表头属平台真实数据）；产出 Excel 台账（归属周期列、按实际支付日期排序、合计）+ 审批单合订 PDF（按日期排序、每单一书签、封面统计）+ 台账报告.json。复用 auth/navigator/filter/data_extractor/batch_export_v5/utils 全套内核；默认凭据取自 .env（GUI 预填可改）；打包 `OwnerRentTool.spec` + `scripts/build_owner_rent_tool.py` |

---

## 3. 技术栈

| 层级 | 技术 | 用途 |
|------|------|------|
| 语言 | Python 3.11+ | 核心逻辑 |
| 浏览器自动化 | Playwright ≥1.40.0 | 登录、导航、数据提取、PDF 打印 |
| 数据处理 | Pandas + openpyxl | Excel 读写、台账生成 |
| PDF 处理 | PyMuPDF + pypdf + reportlab | PDF 合并、切分、图片转 PDF |
| 图像处理 | Pillow | 截图、OCR 预处理 |
| OCR | ddddocr | 验证码自动识别（CLI 默认；GUI 可手动输入验证码） |
| 测试 | pytest | 单元测试 + 集成测试（1193 passed） |

---

## 4. 文件结构

### 4.1 核心入口

| 文件 | 说明 |
|------|------|
| `run_platform.py` | **统一入口**，配置驱动 8 阶段调度，含断点续跑+CI |
| `main.py` | FSSC主入口，Orchestrator 6步流水线（可通过 run_platform 或独立运行） |
| `merge_abc.py` | ABC三系统联动合并，凭证+回单+付款单+发票+附件+审批 → 6级排序合并PDF |
| `fix_vouchers_and_receipts.py` | 补凭证+回单去重，为项目合并PDF补入BIP凭证页+回单去重+中行筛选 |
| `verify_abc.py` | 一对一核实，逐条验证合并PDF的金额/收款人/页面顺序 |
| `download_payments.py` | 付款单+审批附件下载（按 项目-标题 组织，每条一个PDF，不含银行回单） |
| `owner_rent_ledger.py` | 业主租金台账内核：付款池会计按收款方/实际支付日期筛选已付款记录 → 付款流程审批单 → 付款费用归属周期解析 → 台账 xlsx + 审批单合订 PDF（分支 feature/owner-rent-ledger） |
| `owner_rent_gui.py` | 业主租金台账 GUI（tkinter 全中文：凭据取自 .env / 某业主 / 2018-01-01 起） |
| `OwnerRentTool.spec` | 业主租金台账工具 PyInstaller 单文件打包配置 |
| `download_tool_gui.py` | 泛用 GUI 下载工具（tkinter 全中文，手动凭据/项目/单据/日期/路径/无头） |
| `DownloadTool.spec` | GUI 工具 PyInstaller 单文件打包配置 |
| `platform.toml` | 阶段配置（时序+参数），单文件控制全流程（含 download-payments 独立按需阶段） |
| `config.py` | 全局配置（账簿映射/UI常量/目录路径/凭据解密） |

### 4.2 自动化核心

| 文件 | 职责 |
|------|------|
| `orchestrator.py` | 主协调器，调度 6 步流水线（FSSC阶段） |
| `browser_manager.py` | Playwright 浏览器生命周期，Worker Page 池 |
| `auth.py` | SSO 登录，ddddocr 验证码识别，3 次重试 |
| `navigator.py` | 门户 → FSSC → 付款池会计（含token重试+回退登录） |
| `filter.py` | 筛选条件设置（日期、业务来源） |
| `data_extractor.py` | 表格数据提取，30+ 列映射 |
| `page_utils.py` | 安全点击、元素等待、错误恢复 |
| `ui_selectors.py` | 所有 CSS 选择器集中管理（v3.8 自 selectors.py 改名，根治与标准库同名冲突） |

### 4.3 BIP 凭证系统

| 文件 | 职责 | 状态 |
|------|------|------|
| `bip_export_vouchers.py` | BIP凭证列表自动导出（API监听+直接调用+分页） | ✅ |
| `bip_match_v2.py` | V2匹配引擎（4级递进+金额验证+跨期间搜索） | ✅ |
| `bip_print_final.py` | 生产版 BIP凭证打印，智能导航+递归frame+断点续打 | ✅ |
| `voucher_cutter.py` | 凭证PDF裁切+信息提取 | ✅ |
| `voucher_linker.py` | 4维验证+台账更新 | ✅ |

### 4.4 PDF 导出流水线

| 文件 | 职责 |
|------|------|
| `print_worker.py` | 审批表打印 |
| `print_detail.py` | 详情页处理，打印审批历史 |
| `attachment_manager.py` | 附件/发票下载 |
| `application_exporter.py` | 申请单及审批表导出 |
| `pdf_merger.py` | PDF 合并 |
| `worker_agent.py` | 单条记录完整流水线 |
| `batch_export_v5.py` | V5 批量导出核心（被 download_payments 复用；附件下载按 URL/内容指纹去重，跨记录复用缓存） |
| `download_payments.py` | 按项目-标题下载付款单+审批附件（实际支付日期筛选，8种来源——发票补录单分流至 invoice_supplement；页指纹去重，扫描件按像素指纹参与） |

**重复附件三层去重（2026-10-29）**：

1. **下载端·同 URL**：一条记录内同一 URL 只下载一次（平台常把同一附件同时挂在附件区与发票区，旧逻辑会存成 `name.pdf` + `name_1.pdf`）。
2. **下载端·同内容**：不同 URL 但字节 SHA-256 相同只落盘第一份；同一 URL 在整次任务内命中 run 级缓存（`output/payments_tmp/_attachment_cache`），不再走网络。
3. **合并端·页指纹**：整份文件逐页比对——有文本层的页用清洗文本（整行去水印）SHA-256，无文本层的扫描页用 72dpi 灰度渲染像素 SHA-256，空白页/纯水印文本页跳过；指纹序列相同的附件只并入一份。

跨单据的相同页（如同一份合同被两笔付款引用）**不删除**——每个单据的合并件必须能独立作为完整凭证。视觉相近但像素不同的页面（合同不同页、同类版式票据）不参与判重，宁重复不误删。

### 4.5 台账 + 银行回单

| 文件 | 职责 |
|------|------|
| `ledger_export.py` | 生成美化 Excel 台账 |
| `ledger_reader.py` | 从 Excel 读取标准化 PaymentRecord |
| `gen_combined_payment_ledger.py` | 合并台账生成器（全部5种业务来源） |
| `receipt_cutter.py` | 从多笔回单 PDF 精准提取单笔回单 |
| `receipt_extractor_gui.py` | 回单裁切 GUI（桌面工具） |
| `match_engine.py` | 5 维度加权评分引擎 |
| `match_and_verify.py` | 全量匹配 → verified/unverified 分类 |
| `receipt_matcher.py` | 下载报告回单匹配（金额+付款人身份【账号优先】一致，跨文件回单号去重，xlsx 分级报告） |
| `invoice_supplement.py` | 发票补录单（AP08）下载：独立查询页筛审批通过 → viewDocDetail 详情 → 审批表+附件合并（制单日期过滤，字段自适应） |

### 4.6 工具模块 (utils/)

| 文件 | 职责 |
|------|------|
| `utils/ledger_utils.py` | 台账读取、金额转换、文件名清理 |
| `utils/voucher_utils.py` | 凭证号归一化、PDF查找 |
| `utils/pdf_utils.py` | PDF合并/拆分/提取/打开(open_pdf统一入口) |
| `utils/text_utils.py` | 公司名称标准化 |
| `utils/report_utils.py` | Excel报告生成、颜色样式 |
| `utils/page_classify.py` | 页面/文件分类纯函数（付款单/审批/混合页判定） |
| `utils/bank_parsers.py` | 银行回单字段解析纯函数（中行BOC/建行CCB） |

### 4.7 平台化模块

| 文件 | 职责 |
|------|------|
| `scripts/build_exe.py` | onedir 打包脚本（pytest→PyInstaller→复制浏览器→配置） |
| `scripts/build_download_tool.py` | 下载工具 打包脚本（PyInstaller→复制浏览器到 browsers/→复制 .env；离线可用） |
| `scripts/bundle_browser.py` | Playwright Chromium 复制（含 locales 裁剪） |
| `dev/smoke_test_exe.py` | exe 黑盒冒烟（启动→窗口验证→进程清理，frozen 环境验证） |
| `dev/run_pyflakes.py` | pyflakes 全量检查入口（65 文件 0 问题） |
| `scripts/ci_check.py` | 本地 CI 质量门禁 |
| `encrypt_credentials.py` | 凭据加密（ENC: 格式） |
| `secrets_manager.py` | 加密凭据透明解密 |
| `alert.py` | 告警管理（webhook/日志降级） |
| `logger.py` | 结构化日志 |
| `audit_log.py` | 审计日志 |

### 4.8 测试

```
tests/ — 56个测试文件，1066个测试通过（16 skipped）
```

---

## 5. 平台阶段流水线

```
python run_platform.py --stage all

  fssc       → main.py --headless         (198条记录下载+台账生成+对账)
  bip-export → bip_export_vouchers.py     (4账簿凭证导出)
  bip-match  → bip_match_v2.py            (V2匹配, 198条全匹配)
  bip-print  → bip_print_final.py         (凭证PDF打印)
  receipts   → match_and_verify.py        (银行回单匹配)
  merge      → merge_abc.py               (ABC三源合并, 198个PDF)
  fix        → fix_vouchers_and_receipts.py (回单去重+凭证修正)
  verify     → verify_abc.py              (198/198 = 100%核实)
```

> 另有独立按需阶段 `download-payments`（默认 `enabled=false`，不参与 `--stage all`），用于单独下载付款单+审批附件：
> `python run_platform.py --stage download-payments` 或 `python download_payments.py --headless`

### 常用命令

```bash
python run_platform.py --stage all            # 全流程
python run_platform.py --stage all --resume   # 断点续跑
python run_platform.py --stage all --dry-run  # 干跑查看
python run_platform.py --stage merge          # 单阶段
python run_platform.py --list                 # 查看阶段列表
python run_platform.py --doctor               # 只跑测试
python run_platform.py --ci                   # 完整 CI
```

---

## 6. 账簿映射（config.py 单一数据源）

| 公司代码 | 项目名称 | 账簿简称 | 账簿全称 |
|---------|---------|---------|---------|
| 90001 | 金湾 | 金湾 | 金湾广场项目 |
| 90002 | 茶溪 | 茶溪 | 茶溪商业街项目 |
| 90000 | 示例综合项目 | 示例 | 示例商业管理有限公司 |
| 90003 | 园洲 | 园洲 | 园洲商务中心项目 |

---

## 7. 业务来源编码

| 业务来源 | 编码 | 参与ABC合并 |
|----------|------|-----------|
| 差旅报销单 | TE02 | ✅ |
| 合同付款单 | AP06 | ✅ |
| 业务招待报销单 | TE06 | ✅ |
| 合同分摊付款单 | AP09 | ✅ |
| 付款单 | AP01 | ✅ |

---

## 8. 环境变量

| 变量名 | 必填 | 说明 |
|--------|------|------|
| `USERNAME` | ✅ | FSSC登录用户名 |
| `PASSWORD` | ✅ | FSSC登录密码（支持 ENC: 加密） |
| `PORTAL_URL` | ✅ | 门户地址 |
| `FSSC_BASE_URL` | ✅ | FSSC财务共享平台地址 |
| `BIP_USERNAME` | ❌ | BIP登录账号 |
| `BIP_PASSWORD` | ❌ | BIP登录密码 |
| `BIP_URL` | ❌ | BIP系统地址 |
| `DATE_START` | ❌ | 默认起始日期（2026-01-01） |
| `DATE_END` | ❌ | 默认结束日期（2026-06-30） |
| `BUSINESS_SOURCES` | ❌ | 业务来源列表 |
| `MAX_CONCURRENT_AGENTS` | ❌ | 最大并发(默认3) |
| `RECONCILIATION_THRESHOLD` | ❌ | 对账阈值(默认95.0%) |
| `UI_MICRO_WAIT` | ❌ | 微等待(默认0.1s) |
| `UI_INPUT_WAIT` | ❌ | 输入等待(默认0.2s) |
| `UI_CLICK_WAIT` | ❌ | 点击等待(默认0.3s) |
| `UI_RENDER_WAIT` | ❌ | 渲染等待(默认0.5s) |
| `UI_SHORT_WAIT` | ❌ | UI短等待(默认1s) |
| `UI_PAGE_LOAD_WAIT` | ❌ | 页面加载等待(默认3s) |
| `UI_MODAL_WAIT` | ❌ | 弹窗等待(默认5s) |
| `UI_SEARCH_WAIT` | ❌ | 搜索结果等待(默认5s) |
| `UI_DOWNLOAD_SETTLE` | ❌ | 下载完成等待(默认8s) |
| `UI_PROBE_TIMEOUT_MS` | ❌ | 元素探测超时(默认1000ms) |
| `UI_QUICK_TIMEOUT_MS` | ❌ | 元素可见性快速检查(默认2000ms) |
| `UI_CLICK_TIMEOUT_MS` | ❌ | 点击/选择超时(默认3000ms) |
| `UI_ELEMENT_TIMEOUT_MS` | ❌ | 元素等待超时(默认5000ms) |
| `UI_SCREENSHOT_TIMEOUT_MS` | ❌ | 截图超时(默认15000ms) |
| `FSSC_NAV_RETRY_ATTEMPTS` | ❌ | 打开 FSSC 最大尝试次数(默认3) |
| `FSSC_NAV_RETRY_BASE_WAIT` | ❌ | 链路重试退避基数(默认3s，按 3/6/12 递增) |
| `FSSC_PREFLIGHT_TIMEOUT` | ❌ | FSSC TCP 预检超时(默认5s) |
| `UI_LOAD_TIMEOUT_MS` | ❌ | 页面加载超时(默认20000ms) |
| `DEFAULT_TIMEOUT_MS` | ❌ | 页面操作默认超时(默认30000ms) |
| `DOWNLOAD_TIMEOUT_MS` | ❌ | 文件下载超时(默认60000ms) |

---

## 9. 交付物

```
output/
├── 待付池台账_{时间戳}.xlsx          # FSSC导出台账
├── 付款台账_合同及付款单_{时间戳}.xlsx  # 合并台账
├── 对账报告_{时间戳}.md               # 对账报告
├── 审计报告_{时间戳}.md               # 审计报告
├── records/                           # 198个FSSC工单附件+合并PDF
├── bip_voucher_pdfs/                  # BIP凭证PDF
├── bip_voucher_split/                 # BIP凭证拆分
├── BankReceiptMatch/                  # 银行回单匹配结果
├── 合并PDF_{日期}/                    # merge_abc输出
├── 最终合并PDF_{日期}/                # fix+最终产出
│   ├── {项目}_{业务来源}_{收款人}_{金额}元_{单据编号}.pdf  (198个)
│   └── 核对台账_{日期}.xlsx           (198/198 ≈ 100%)
└── download_payments/                 # 独立按需下载（付款单+审批附件，不含回单）
    ├── {项目}/{标题}/{单据编号}_{业务来源}_{收款人}_{金额}元.pdf
    ├── 下载报告.json                  # 含 amount/payee/汇出账户名称等匹配字段
    └── 回单匹配/                      # receipt_matcher 输出
        ├── 回单匹配报告.xlsx          # 红黄绿分级（一致/需复核/不符/未找到）
        └── 已匹配/{单据编号}_{金额}元.pdf  # 命中回单切片
```

---

## 10. 代码质量

| 指标 | 值 |
|------|-----|
| 测试通过 | 1066 |
| 测试失败 | 0 |
| pyflakes 问题 | 0 |
| 日志覆盖 | 20+个模块（log_console 统一） |
| sleep 常量化 | 全量（含子秒级4常量） |
| timeout 常量化 | 全量（含6级超时常量） |
| PDF资源泄漏 | 0（doc.close() 全部在 finally 块中） |
| PDF操作统一 | open_pdf/extract_text_from_page/get_page_count/merge_pdfs |
| 死代码 | 0 |
| 裸 except | 0 |
| 静默 except（吞错误） | 0（全量清除） |
| 死常量 | 0 |
| 账簿映射数据源 | 1处（config.py） |
| env-overridable 常量 | 21个（12原有+9新增） |
| utils/ 测试覆盖 | 7/7 (100%) |
| _log 重复定义 | 0（统一到 logger.log_console） |
| parse_amount 重复 | 0（统一到 to_float） |
| Excel 颜色常量重复 | 0（统一到 ColorScheme） |
| safe_filename 重复 | 0（统一到 utils.ledger_utils） |
| fitz.open/get_text 直调 | 0（统一到 open_pdf/extract_text_from_page） |
| 类型注解缺失 | 0（全量补全 -> None/str/bool等） |
| 硬编码金额容差 | 0（统一到 config.AMOUNT_TOLERANCE） |
| print()警告→log_error | 0（全量迁移） |
| 进度print()→log_console | 0（全量迁移） |
| 银行回单解析重复 | 0（提取到 utils/bank_parsers.py） |
| 优化轮次 | 18轮 |
| 独立按需下载脚本 | download_payments.py（复用 BatchExporterV5，不含银行回单） |

---

## 11. 注意事项

1. **FSSC_BASE_URL 必须配置**: `.env` 中必须设置 `FSSC_BASE_URL=http://fssc.REDACTED_DOMAIN.com`，无默认值
2. **凭据加密（已启用）**: 根目录与交付物 `.env` 中的 4 个凭据字段已加密为 ENC: 格式；换机时 `.env` 与 `.secret.key` 必须成对携带，密钥丢失无法解密；新增凭据用 `python encrypt_credentials.py` 重新加密；**密码修改后**运行 `dev\update_credentials.bat` 更新（.env 凭据失效会导致 CLI/脚本登录报「用户名或密码错误」，GUI 手动输入不受影响）
3. **BIP 凭证数据**: BIP 系统中 2026 年凭证可能尚未全部录入，bip-print 阶段部分凭证会失败（非代码问题）
4. **耗时**: 全流程约需 50-60 分钟（FSSC下载 40-50 分钟 + 其余阶段 10 分钟）
5. **断点续跑**: 如中途失败，使用 `--resume` 跳过已成功阶段
6. **打包**: `python scripts/build_exe.py` 构建 onedir 分发包（~849MB），需 Playwright Chromium 外置；GUI 下载工具用 `python scripts/build_download_tool.py` 构建**瘦身 exe + 整合浏览器**（~800MB，离线可用）
7. **浏览器 revision（源码模式）**: 全局 ms-playwright 的 chromium-1223 可能被外部清理；`browser_manager` 会自动回退项目根 `browsers/`（内置 1223，与 playwright 1.60.0 绑定，升级需同步）

---

*SPEC v3.8 — 2026-09-18 — 全面代码审查（代码审查报告_2026-09-18.md：P0×4/P1×10/P2×9/P3×8）并修复全部 P0/P1 与主要 P2：路径穿越防护（resolve_under + safe_filename 过滤 `..` + rmtree 二次校验）、verify_abc 金额提取防裸整数误判、回单占用防串用、SSO token 日志脱敏、页指纹全文 hash、跨页回单保留、详情 frame 兜底校验防张冠李戴、断点续跑与保存目录脱钩+原子合并（.part→rename）、状态文件原子写、partial 状态机补全、selectors.py 改名 ui_selectors.py（根治标准库同名冲突，spec hiddenimports 已同步）、尾号匹配收紧、BIP 容差收口 0.01、附件 %PDF 魔数校验、browser_manager log_console 缺失导入修复，1193 测试通过（+31）；v3.8 增补定稿（2026-09-19）：详情 iframe 残留修复（frames 只增不减致薪酬连续失败，关闭时真正移除详情类 iframe）+ 薪酬组 payee 归属（类别缺失按同批次同付款对象归组）+ GUI 标题版本号（config.APP_VERSION）+ 日志轮转（automation/debug 10MB 自动轮转），1198 测试通过；SPEC v3.7 — 2026-09-18 — 凭据加密（.env 4字段 ENC: 化，密钥随交付物，改密后 `dev\update_credentials.bat` 更新）+ 图片转 PDF 横竖排自适应（横版图片不再压成竖排）+ 银行回单匹配（receipt_matcher：金额一致+付款人身份账号优先，跨文件回单号去重，薪酬分组求和，内部划转一收一付消歧，发票补录单免匹配，GUI 面板+CLI）+ 发票补录单下载（invoice_supplement：独立查询页筛审批通过，viewDocDetail 详情，审批表+附件合并，制单日期过滤字段自适应，实测 17 条审批通过/3 条端到端通过）+ 停止功能修复（stopped 消息复位/登录导航检查点/关闭超时）+ DEBUG 日志（logs/debug.log，GUI 勾选框+CLI --debug，六模块埋点）+ 浏览器兜底（全局 1223 被清时自动回退项目内置 browsers/），1162 测试通过；核心算法详见 `算法实现.md`；v3.6.2 — 2026-08-20 — 迁移后固化版：GUI exe 构建+冒烟通过（dev/smoke_test_exe.py），修复 cryptography 缺包/spec SPECPATH/核查报告 sys.exit 中断/chromium-1223 失配（v3.6）+ 空文本页指纹碰撞误删附件（v3.6.1，人工检测通过）+ 同类隐患全量排查修复 merge_abc 4处/GUI 2处（v3.6.2，1073 测试通过）；2026-08-11 — 一条命令跑通全流程(198/198=100%)，download_payments 实际支付日期 7 月 41/41 下载成功，新增 GUI 下载工具（单exe打包）及 6 项 BUG 修复（含验证码手动输入）*
