# FSSC 财务共享平台自动化系统 — SPEC

> **更新日期**: 2026-08-04
> **版本**: v3.2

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

---

## 3. 技术栈

| 层级 | 技术 | 用途 |
|------|------|------|
| 语言 | Python 3.11+ | 核心逻辑 |
| 浏览器自动化 | Playwright ≥1.40.0 | 登录、导航、数据提取、PDF 打印 |
| 数据处理 | Pandas + openpyxl | Excel 读写、台账生成 |
| PDF 处理 | PyMuPDF + pypdf + reportlab | PDF 合并、切分、图片转 PDF |
| 图像处理 | Pillow | 截图、OCR 预处理 |
| OCR | ddddocr | 验证码自动识别 |
| 测试 | pytest | 单元测试 + 集成测试（961 passed） |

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
| `platform.toml` | 8 阶段配置（时序+参数），单文件控制全流程 |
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
| `selectors.py` | 所有 CSS 选择器集中管理 |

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
| `batch_export_v5.py` | V5 批量导出核心 |

### 4.5 台账 + 银行回单

| 文件 | 职责 |
|------|------|
| `ledger_export.py` | 生成美化 Excel 台账 |
| `ledger_reader.py` | 从 Excel 读取标准化 PaymentRecord |
| `gen_combined_payment_ledger.py` | 合并台账生成器（全部5种业务来源） |
| `receipt_cutter.py` | 从多笔回单 PDF 精准提取单笔回单 |
| `receipt_extractor.py` | 回单裁切 GUI（桌面工具） |
| `match_engine.py` | 5 维度加权评分引擎 |
| `match_and_verify.py` | 全量匹配 → verified/unverified 分类 |

### 4.6 工具模块 (utils/)

| 文件 | 职责 |
|------|------|
| `utils/ledger_utils.py` | 台账读取、金额转换、文件名清理 |
| `utils/voucher_utils.py` | 凭证号归一化、PDF查找 |
| `utils/pdf_utils.py` | PDF合并/拆分/提取/打开(open_pdf统一入口) |
| `utils/text_utils.py` | 公司名称标准化 |
| `utils/report_utils.py` | Excel报告生成、颜色样式 |

### 4.7 平台化模块

| 文件 | 职责 |
|------|------|
| `scripts/build_exe.py` | onedir 打包脚本（pytest→PyInstaller→复制浏览器→配置） |
| `scripts/bundle_browser.py` | Playwright Chromium 复制（含 locales 裁剪） |
| `scripts/ci_check.py` | 本地 CI 质量门禁 |
| `encrypt_credentials.py` | 凭据加密（ENC: 格式） |
| `secrets_manager.py` | 加密凭据透明解密 |
| `alert.py` | 告警管理（webhook/日志降级） |
| `logger.py` | 结构化日志 |
| `audit_log.py` | 审计日志 |

### 4.8 测试

```
tests/ — 52个测试文件，961个测试通过
```

---

## 5. 平台 8 阶段流水线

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
└── 最终合并PDF_{日期}/                # fix+最终产出
    ├── {项目}_{业务来源}_{收款人}_{金额}元_{单据编号}.pdf  (198个)
    └── 核对台账_{日期}.xlsx           (198/198 ≈ 100%)
```

---

## 10. 代码质量

| 指标 | 值 |
|------|-----|
| 测试通过 | 961 |
| 测试失败 | 0 |
| pyflakes 问题 | 0 |
| 日志覆盖 | 20+个模块（log_console 统一） |
| sleep 常量化 | 全量（含子秒级4常量） |
| timeout 常量化 | 全量（含6级超时常量） |
| 死代码 | 0 |
| 裸 except | 0 |
| 静默 except（吞错误） | 0（全量清除） |
| 死常量 | 0 |
| 账簿映射数据源 | 1处（config.py） |
| env-overridable 常量 | 21个（12原有+9新增） |
| utils/ 测试覆盖 | 5/5 (100%) |
| _log 重复定义 | 0（统一到 logger.log_console） |
| parse_amount 重复 | 0（统一到 to_float） |
| Excel 颜色常量重复 | 0（统一到 ColorScheme） |
| safe_filename 重复 | 0（统一到 utils.ledger_utils） |

---

## 11. 注意事项

1. **FSSC_BASE_URL 必须配置**: `.env` 中必须设置 `FSSC_BASE_URL=http://fssc.REDACTED_DOMAIN.com`，无默认值
2. **凭据加密**: 建议运行 `python encrypt_credentials.py` 对 .env 中的密码使用 ENC: 格式加密
3. **BIP 凭证数据**: BIP 系统中 2026 年凭证可能尚未全部录入，bip-print 阶段部分凭证会失败（非代码问题）
4. **耗时**: 全流程约需 50-60 分钟（FSSC下载 40-50 分钟 + 其余阶段 10 分钟）
5. **断点续跑**: 如中途失败，使用 `--resume` 跳过已成功阶段
6. **打包**: `python scripts/build_exe.py` 构建 onedir 分发包（~849MB），需 Playwright Chromium 外置

---

*SPEC v3.2 — 2026-08-04 — 一条命令跑通全流程(198/198=100%)，代码质量15轮优化，961测试通过*
