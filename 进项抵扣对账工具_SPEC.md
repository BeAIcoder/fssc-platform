# 进项抵扣对账工具 - 技术规格（SPEC）

> 版本：v1.0 ｜ 分支：`feature/input-vat-ledger` ｜ 关联：PRD / 使用说明 / DEBUG与口径说明

## 1. 系统架构

```
input_vat_gui.py (tkinter GUI, worker thread + asyncio)
    └─ InputVatLedger (input_vat_ledger.py, 内核+CLI)
         ├─ 链路A 发票补录单 ── 复用 InvoiceSupplementDownloader (invoice_supplement.py)
         │      open_query_page / filter_approved / collect_rows / open_detail
         │      / row_to_record / _ensure_detail_closed
         ├─ 链路B 付款池会计 ── 复用 DataFilter(实际支付日期) + Navigator
         │      + owner_rent_ledger._RAW_FIELD_MAP getData 快速通道
         │      + BatchExporterV5.open_detail / extract_attachments / download_attachments
         ├─ 发票解析 ── invoice_pdf_parser.py (纯函数, fitz)
         ├─ 分类/去重/兜底 ── _classify_invoice / invoice_dedupe_key / _fill_missing_tax
         ├─ 产出 ── build_ledger_xlsx (openpyxl) / merge_invoice_bundle (fitz) / 台账报告.json
         └─ DEBUG ── debug_trace.DebugRun (trace.jsonl + dump + summary)
```

## 2. 模块清单（新增，全部在仓库根/约定目录）

| 模块 | 职责 | 行数级 |
| --- | --- | --- |
| `input_vat_ledger.py` | 内核：两链路采集 + 分类 + 产出 + CLI | ~1700 |
| `input_vat_gui.py` | tkinter GUI（凭据/窗口/来源/开关，验证码弹窗，日志面板） | ~460 |
| `invoice_pdf_parser.py` | 发票/票据 PDF 文本解析（纯函数，只依赖 fitz） | ~560 |
| `debug_trace.py` | DEBUG 运行采集器（JSONL/dump/summary） | ~160 |
| `dev/analyze_debug.py` | DEBUG 结果分析器（问题清单输出） | ~120 |
| `dev/rebuild_input_vat_ledger.py` | 离线重算（dump+缓存PDF → 台账/打印册/报告） | ~120 |
| `InputVatTool.spec` / `scripts/build_input_vat_tool.py` / `input_vat_gui.py` | GUI EXE 打包链 | — |

## 3. 关键算法与口径

### 3.1 发票/票据文本解析（invoice_pdf_parser）
- **归一**：NFKC（康熙部首「电⼦」→「电子」、全角→半角）；
- **发票号码**：inline `发票号码[:：]\d{20}` → 裸行 `^\d{20}$`（排除 银行/账号/电话 等噪声行，防银行账号 20 位误配）→ inline 8 位老式；
- **开票日期**：inline → 裸行首个 `YYYY年MM月DD日`（行程单=填开日期，实测值序正确）；
- **购销方**：公司名扫描（贪婪至最后单位后缀）+ 18 位税号提取 → 按出现顺序「名称+税号」配对，税号命中 `KNOWN_BUYER_TAXIDS` 或名称命中本方关键词判买方；无法配对时按关键词兜底；
- **金额三元组**（¥ 序列）：①算术配对（a+b≈c，全序扫描）→ ②「价税合计/（小写）」标记定位合计 + 票面税率反推（other≈total×r/(1+r) 判税额，否则判不含税）→ ③两值启发；¥ 允许与数字分行；
- **航空行程单**：CNY 序列（数字内空格归一）五元组校验（票价+燃油+税+基金+其他=合计）；税额=票面「增值税税额」，不含税=合计−税额（与平台报销详情一致）；
- **铁路/公路客票**：票面÷1.09×9% / ÷1.03×3% 计算抵扣；
- **旅客运输判定**：只作用于**品目行**（`*` 开头行项目，如 `*交通运输服务*客运服务费`）——全文匹配会被地址「民航路」误命中。

### 3.2 附件识别（_is_invoice_like，顺序敏感）
①名称排除表（水单/合同/**申报表**/验收单/回单/收据/凭证/截图…）→ ②invoice 子目录放行 → ③名称关键词（发票/行程单/火车票/汽车票/客票…）→ ④PDF 内容判定（价税合计/发票号码/票据特征；非发票凭证内容再排除）→ ⑤图片仅名称含发票字样才收。
⚠️ 顺序不可换：「增值税及附加税费申报表.pdf」因含「增值税」会被平台分类进 invoice/ 目录。

### 3.3 窗口规则
- 服务端查询窗口 = 日期起点 − lookback（默认 60 天），补录单按制单日期、付款池按实际支付日期；
- 保留：制单/付款日期 ≥ 起点 **或** 审批完成 ≥ 起点；两者未知保守保留；
- 审批完成时间优先级：行数据 `updateDate`（epoch ms）→ `glDate` → 详情 DOM 审批日志 → 页面内 fetch getCommentsById → Python 直连。

### 3.4 分类判定（_classify_invoice）
1. 专用发票 → 可抵扣「专用发票」；
2. 旅客运输（ticket_kind air/rail/road 或品目行命中）→ 可抵扣；
3. 类型未知 + 有税率 → 可抵扣「待确认」；
4. 其余 → 排除（纸质普票/货运普票/餐饮/绿化等，原因入报告）。
finalize 分离：无票面金额 → dropped「无票面金额」；旅客运输**电子普票**（非客票/专票）→ 「待定」页（`--include-passenger-einvoice` 纳入）；税额缺失 → 按票面税率反推并备注。

### 3.5 去重
跨链路按 `invoice_no`；无号码按 含税+开票日期+销售方；全空键不去重（保护扫描件）。

## 4. 稳健性机制（实机验证）

| 机制 | 场景 |
| --- | --- |
| 详情两级恢复 | 清 iframe+切页签 → 重试 → URL 兜底（pre-frame 基线防张冠李戴）→ 重新导航+重设筛选再试；0929 终验 29/29 全开 |
| 附件幂等缓存 | 发票PDF/{单据号}/ 子目录递归扫描，重跑不重下 |
| 原子写入 | 台账/打印册 .part → os.replace；打印册被占用自动另存 _新HHMMSS |
| DEBUG 采集 | 每事件 JSONL + 单据级 dump + summary；`dev/analyze_debug.py` 出问题清单 |
| GBK 防护 | 入口 stdout/stderr UTF-8 包装；bat 纯 ASCII + CRLF；中文参数走 py 包装器 |

## 5. 接口

### CLI
```
python input_vat_ledger.py --date-start 2026-09-01 [--date-end] [--lookback-days 60]
    [--sources 差旅报销单,付款单] [--limit N] [--skip-supp|--skip-pool]
    [--include-all] [--include-passenger-einvoice] [--output-dir]
    [--username/--password] [--headless] [--debug-run] [--debug]
```

### GUI（input_vat_gui.py）
登录信息（.env 预填）/ 日期窗口 / 前移天数 / 付款池来源多选 / 链路A开关 /
无头+DEBUG采集 / 待定纳入开关 / 纳入全部 / 保存路径 / 验证码弹窗 / 日志面板。

### 产出物
```
output/input_vat_ledger/
├── 台账/进项抵扣对账台账_<期间>.xlsx   # 汇总 + 每项目 + 待定页
├── 进项发票合并打印_<期间>.pdf         # 封面+分节+书签
├── 台账报告.json                       # 明细/未纳入/待定/排除原因
├── 发票PDF/<单据号>/<分类>/            # 附件缓存（幂等）
└── (../input_vat_ledger_dev/run_*/)    # DEBUG 采集
```

## 6. 测试基线

- 单测 87 例（解析器版式/金额策略/分类/窗口/附件识别/台账/打印册）；
- 全项目回归 **1616 passed / 16 skipped**；
- 实机全量 9 月：26 张 / ¥3,584,472.56 / 可抵 ¥177,027.58，与离线重算逐数一致；
- DEBUG 两轮累计定位修复 17 类问题（见 DEBUG与口径说明.md）。

## 7. 打包形态

`dist/进项抵扣对账工具/`：onefile exe（~91MB，tkinter GUI）+ browsers/（Chromium 1223 离线整合）+ .env（ENC:）+ .secret.key + ASCII 启动 bat。ddddocr 排除（GUI 验证码走弹窗）。打包脚本含旧进程清理、浏览器复制、凭据成对携带校验。

## 8. 已知边界

- 红字发票按票面负数入账，未单独标注；
- 旅客运输票不做员工在职校验；农产品收购等计算抵扣未覆盖；
- 图片/扫描件发票无文本层：字段留空标「需人工核对」，仍进台账与打印册；
- 平台页面改版时：按 DEBUG dump 补 `_HEADER_SYNONYMS` 同义词/选择器。
