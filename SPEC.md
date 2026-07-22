# FSSC 财务共享平台自动化系统 — SPEC

> **更新日期**: 2026-07-17
> **版本**: v2.0

---

## 1. 项目定位

**企业财务共享平台（FSSC）+ BIP凭证 + 银行回单三系统联动自动化系统**。通过浏览器自动化（Playwright）驱动FSSC平台和BIP财务云，完成数据提取、PDF批量导出、台账生成、银行回单匹配核对、凭证打印、三系统PDF合并等全流程财务自动化。

---

## 2. 核心功能

| # | 功能 | 描述 |
|---|------|------|
| 1 | **数据提取** | 登录 FSSC 付款池会计页面，按日期范围和业务来源筛选，分页提取 30+ 字段的记录 |
| 2 | **PDF 批量导出** | 逐条记录：打印审批表 → 下载附件/发票 → 导出申请单 → 合并为单个 PDF |
| 3 | **台账生成** | 按业务来源生成美化的 Excel 付款台账（含小计、合计、格式美化） |
| 4 | **银行回单匹配** | 回单 PDF 精准切分 → 5 维度加权匹配 → 核对 → 分类输出 verified/unmatched |
| 5 | **对账** | 台账记录 vs 页面记录自动比对，生成匹配率报告 |
| 6 | **API 分析** | 拦截浏览器网络请求，发现平台 API 端点，评估直接调用可行性 |
| 7 | **BIP凭证打印** | 用友YonBIP自动登录→账簿切换→凭证搜索→PDF打印→断点续打 |
| 8 | **BIP凭证匹配** | V2 4级递进匹配(凭证号+金额→金额修正→摘要消歧→拆单)+摘要分类 |
| 9 | **ABC三系统联动合并** | 以台账为引导，合并凭证(B)+回单/付款单/附件/审批(A+C)为6级排序PDF |
| 10 | **补凭证+回单去重** | 为项目合并PDF补入BIP凭证首页，平安/建行回单去重，中行回单按金额筛选 |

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
| HTTP 客户端 | aiohttp | API 直接调用 |
| 测试 | pytest | 单元测试 + 集成测试 |

---

## 4. 文件结构

### 4.1 核心入口

| 文件 | 说明 |
|------|------|
| `main.py` | **FSSC主入口**，Orchestrator 6步流水线 |
| `merge_abc.py` | **ABC三系统联动合并**，凭证+回单+付款单+发票+附件+审批 → 6级排序合并PDF |
| `fix_vouchers_and_receipts.py` | **补凭证+回单去重**，为项目合并PDF补入BIP凭证页+回单去重+中行筛选 |
| `verify_abc.py` | **一对一核实**，逐条验证合并PDF的金额/收款人/页面顺序 |
| `download_filtered_docs.py` | 剔除版台账的合同付款单+付款单导出 |

### 4.2 自动化核心

| 文件 | 职责 |
|------|------|
| `orchestrator.py` | 主协调器，调度 6 步流水线 |
| `browser_manager.py` | Playwright 浏览器生命周期，Worker Page 池 |
| `auth.py` | SSO 登录，ddddocr 验证码识别，3 次重试 |
| `navigator.py` | 门户 → FSSC → 付款池会计 |
| `filter.py` | 筛选条件设置（日期、业务来源） |
| `data_extractor.py` | 表格数据提取，30+ 列映射 |
| `page_utils.py` | 安全点击、元素等待、错误恢复 |
| `selectors.py` | 所有 CSS 选择器集中管理 |

### 4.3 PDF 导出流水线

| 文件 | 职责 |
|------|------|
| `batch_export_v5.py` | V5 批量导出核心 |
| `print_worker.py` | 审批表打印 |
| `print_detail.py` | 详情页处理，打印审批历史 |
| `attachment_manager.py` | 附件/发票下载 |
| `application_exporter.py` | 申请单及审批表导出 |
| `pdf_merger.py` | PDF 合并 |
| `worker_agent.py` | 单条记录完整流水线 |

### 4.4 台账生成

| 文件 | 职责 |
|------|------|
| `ledger_export.py` | 生成美化 Excel 台账 |
| `ledger_reader.py` | 从 Excel 读取标准化 PaymentRecord |
| `gen_combined_payment_ledger.py` | 合同付款单+付款单合并台账 |
| `update_ledger_marks.py` | 台账标记更新 |

### 4.5 银行回单匹配 + 合并重建

| 文件 | 职责 |
|------|------|
| `receipt_cutter.py` | 从多笔回单 PDF 精准提取单笔回单 |
| `receipt_extractor.py` | 回单裁切 GUI |
| `match_engine.py` | 5 维度加权评分引擎 |
| `match_and_verify.py` | 全量匹配 → verified/unverified 分类 |
| `rebuild_merge_pdf.py` | 按凭证→回单→审批→发票→附件5级重合并 |

### 4.6 BIP 凭证系统

| 文件 | 职责 | 状态 |
|------|------|------|
| `bip_print_final.py` | **生产版** BIP凭证打印，智能导航+递归frame+断点续打 | ✅ |
| `bip_match_v2.py` | **V2匹配引擎**，4级递进+金额验证+摘要分类 | ✅ |
| `bip_full_rebuild.py` | 全量重建合并PDF(5级排序) | ✅ |
| `bip_batch_print_v2.py` | 半自动批量打印 | ✅ |
| `bip_print_matched.py` | 逐条半自动打印 | ✅ |
| `bip_verify_all.py` | PDF与台账全量核对 | ✅ |
| `bip_verify_vouchers.py` | 三方交叉核对 | ✅ |
| `voucher_cutter.py` | 凭证PDF裁切+信息提取 | ✅ |
| `voucher_linker.py` | 4维验证+台账更新 | ✅ |
| `gen_bip_guide.py` | 生成BIP操作指引 | ✅ |
| `run_bip_print.bat` / `run_batch.sh` | BIP打印调度脚本 | ✅ |

### 4.7 测试

```
tests/
├── conftest.py
├── test_api_client.py
├── test_application_exporter.py
├── test_attachment_manager.py
├── test_audit_log.py
├── test_auth.py
├── test_browser_manager.py
├── test_data_extractor.py
├── test_filter.py
├── test_integration.py
├── test_ledger_export.py
├── test_ledger_reader.py
├── test_match_engine.py
├── test_navigator.py
├── test_orchestrator.py
├── test_page_utils.py
├── test_pdf_merger.py
├── test_print_detail.py
├── test_receipt_cutter.py
├── test_reconciliation.py
├── test_selectors.py
├── test_status_tracker.py
└── test_worker_agent.py
```

### 4.8 归档目录

```
archive/
├── deprecated_bip/     (14个已弃用BIP脚本，含bip_full_rebuild.py)
├── deprecated_match/   (2个已弃用匹配脚本)
├── deprecated_verify/  (5个旧版核查脚本，含rebuild_from_existing.py)
├── unreferenced/       (2个无引用模块)
├── dev_debug/          (28个一次性调试脚本)
├── dev_deprecated_versions/ (9个早期迭代版本)
├── logs/               (历史运行日志)
└── temp_artifacts/     (临时测试产物)
```

---

## 5. Orchestrator 6 步流水线

```
Step 1: setup()
  → 启动浏览器 → 登录 → 导航到付款池会计

Step 2: filter_and_export()
  → 筛选条件 → 分页提取 → 导出台账 → 对账

Step 3: process_records()
  → 并发 Worker → 打印审批表 → 下载附件 → 导出申请单 → 合并 PDF

Step 4: analyze_apis()
  → 拦截 API → 生成分析报告

Step 5: generate_final_report()
  → 汇总 → Markdown 报告

Step 6: cleanup()
  → 保存状态 → 关闭浏览器
```

---

## 6. ABC三系统联动合并 (2026-07-17 新增)

### 6.1 系统概述

以 `paymentAccount/` 台账（198条记录）为引导，串联三个独立系统：
- **A**: FSSC 附件/审批（`output/records/` + `output/pdf_exports_v5/`）
- **B**: BIP 凭证（`output/bip_voucher_pdfs/`, `output/bip_voucher_split/`）
- **C**: 银行回单（`output/BankReceiptMatch/verified/`）

### 6.2 6级页面排序

| 页序 | 类别 | 来源 | 文件类型 |
|------|------|------|---------|
| 1 | 凭证 | B | BIP记账凭证PDF |
| 2 | 银行回单 | C | 银行付款回单（去重后） |
| 3 | 付款单 | A | 报销单审批表 |
| 4 | 发票 | A | 电子发票/增值税发票 |
| 5 | 其他附件 | A | 合同/水单/小票等 |
| 6 | 审批流程 | A | print_审批历史 + 审批日志 |

### 6.3 核心技术

| 技术点 | 实现 |
|--------|------|
| 凭证匹配 | 从 `bip_voucher_match_v2.json` 读matched记录；从unmatched的reason字段正则提取凭证号 |
| 付款单补全 | `split_print_pdf`：P1→PAYMENT，P2+→APPROVAL；无v5时从records补全 |
| v5多页拆分 | 报销单审批表>1页时拆分，P1归PAYMENT，P2+归APPROVAL |
| 文件命名 | `{项目}_{业务来源}_{收款人}_{金额}元_{单据编号}.pdf` |

### 6.4 运行结果 (2026-07-17)

| 指标 | 结果 |
|------|------|
| 总记录数 | 198 |
| 凭证覆盖 | 198/198 (100%) |
| 回单覆盖 | 198/198 (100%) |
| 付款单覆盖 | 198/198 (100%) |
| 审批流程覆盖 | 198/198 (100%) |
| 金额一致性 | 198/198 (100%) |
| 收款人一致性 | 198/198 (100%) |

---

## 7. 补凭证+回单去重 (2026-07-17 新增)

以现有项目合并PDF（`output/{项目}_合并PDF/`）为基础：
- **凭证补入**: 从 `output/bip_voucher_pdfs/` 找到凭证PDF，插入为第1页
- **回单去重**: 建行(CCB)/平安(PingAn)同一回单号只保留1页
- **中行筛选**: BOC回单上下2笔，只保留金额与台账一致的页面

**输出**: `output/最终合并PDF_{日期}/`

---

## 8. BIP 凭证查询打印系统

### 8.1 系统信息

| 项 | 值 |
|----|-----|
| 系统名称 | 康旅集团财务云 (用友YonBIP) |
| URL | `https://REDACTED_DOMAIN:18021/#/` |
| 登录方式 | CAS单点登录 |
| 前端框架 | wui (用友自研, React 16.14) |

### 8.2 V2匹配引擎

| 匹配级别 | 说明 | 条数 |
|---------|------|------|
| L1_凭证号+金额 | 凭证号+金额双重验证 | 146 |
| L2_金额修正 | 凭证号错误，金额修正 | 23 |
| L3_摘要消歧 | 金额+摘要消歧 | 0 |
| L4b_跨期间匹配 | 跨期间匹配 | 0 |
| UNMATCHED | BIP中无精确金额匹配 | 29 |

**关键改进**: 旧算法不验证金额导致26%凭证号错误。V2增加金额验证，修正23条，29条UNMATCHED的PDF实际存在（从reason提取凭证号回退查找）。

### 8.3 账簿映射

| 公司代码 | 项目名称 | 账簿简称 |
|---------|---------|---------|
| 90001 | 金湾 | 金湾 |
| 90002 | 茶溪 | 茶溪 |
| 90000 | 示例综合项目 | 示例 |
| 90003 | 园洲 | 园洲 |

---

## 9. 银行回单匹配

### 9.1 多Agent解决方案 (2026-07-17)

3个并行Agent协同修复三个覆盖率问题：
- **Agent1** (凭证): L2金额修正记录用台账原始凭证号回退，+17条
- **Agent2** (付款单): 拆分print_文件补全付款单，+107条
- **Agent3** (审计): 确认数据源为业务现实，非代码缺陷

### 9.2 匹配维度

| 维度 | 权重 | 说明 |
|------|------|------|
| 金额 | 30 | 精确匹配 |
| 日期 | 25 | 日期差越小分越高 |
| 收款人 | 25 | 名称匹配 |
| 收款账号 | 10 | 后4位匹配 |
| 汇出账号 | 10 | 后4位匹配 |

### 9.3 支持银行

| 银行类型 | 银行 | 记录数 | 特殊处理 |
|---------|------|--------|---------|
| PingAn5600 | 平安银行 | 66 | 回单号去重 |
| PingAn8158 | 平安银行 | 52 | 回单号去重 |
| BOC | 中国银行 | 46 | 上下2笔按金额筛选 |
| CCB0956 | 建设银行 | 20 | 回单号去重 |
| CCB0354 | 建设银行 | 14 | 回单号去重 |

---

## 10. 业务来源编码

| 业务来源 | 编码 | 常用 |
|----------|------|------|
| 差旅报销单 | TE02 | ✅ |
| 合同付款单 | AP06 | ✅ |
| 业务招待报销单 | TE06 | ✅ |
| 合同分摊付款单 | AP09 | ✅ |
| 付款单 | AP01 | ✅ |
| 资金划拨单 | AP02 | |
| 借款单 | TE03 | |
| 还款单 | TE04 | |
| 商户结算单 | AP07 | |
| 发票补录单 | AP08 | |
| 薪酬计提单 | SA01 | |
| 薪酬付款单 | SA02 | |
| 分摊费用付款单 | AP03 | |

---

## 11. 环境变量

| 变量名 | 必填 | 说明 |
|--------|------|------|
| `USERNAME` | ✅ | FSSC登录用户名 |
| `PASSWORD` | ✅ | FSSC登录密码 |
| `BIP_USERNAME` | ❌ | BIP登录账号 |
| `BIP_PASSWORD` | ❌ | BIP登录密码 |
| `BIP_URL` | ❌ | BIP系统地址 |
| `PORTAL_URL` | ❌ | 门户地址 |
| `DATE_START` | ❌ | 默认起始日期 |
| `DATE_END` | ❌ | 默认结束日期 |
| `BUSINESS_SOURCES` | ❌ | 业务来源列表 |
| `MAX_CONCURRENT_AGENTS` | ❌ | 最大并发(默认3) |
| `PDF_PRINTER` | ❌ | PDF打印机名称 |

---

## 12. 交付物 (2026-07-17)

```
output/最终合并PDF_20260717/
├── 198个合并PDF (项目_业务来源_收款人_金额元_单据编号.pdf)
└── 最终核对台账_20260717.xlsx

output/合并PDF_20260717/
├── 198个合并PDF (merge_abc生成)
├── 台账_合并校验_20260717.xlsx
└── 核对台账_20260717.xlsx

根目录脚本:
├── merge_abc.py — ABC三系统联动合并
├── verify_abc.py — 一对一核实脚本
├── fix_vouchers_and_receipts.py — 补凭证+回单去重
├── rebuild_from_existing.py — 复用现有合并PDF
├── 使用说明.md — v2.0使用说明
├── 进度存档_20260717.md — 本期进度归档
└── SPEC.md — 本文件
```

---

*SPEC v2.0 — 2026-07-17 — ABC三系统联动合并(6级排序100%覆盖)，补凭证+回单去重，198条全部完成*
