# 项目健康报告 — 做妖审计资料合并工具

> **项目**: 做妖审计资料合并工具 — FSSC+BIP+回单 三系统联动自动化
> **版本**: v2.2
> **检查日期**: 2026-07-31
> **真相源**: `当前进度.md`

---

## 一、总体评估

| 维度 | 评分 | 说明 |
|------|------|------|
| 架构设计 | 9.0/10 | ABC三系统联动合并架构清晰，6级排序合理；平台化调度到位 |
| 代码质量 | 8.5/10 | 核心代码规范，裸except已清零，硬编码凭据已消除 |
| 功能完整性 | 9.5/10 | 198条记录100%覆盖，全部验证通过 |
| 测试覆盖 | 8.5/10 | 967个测试函数/49个测试文件，覆盖所有核心模块 |
| 文档完善度 | 9.0/10 | SPEC+使用说明+进度文件齐全，已收敛为单一真相源 |
| 代码整洁度 | 9.0/10 | 归档已清理，utils共享内核已接入，bip_print_final已模块化 |
| **综合评分** | **8.9/10** | **生产可用，维护状态良好** |

---

## 二、项目规模（实况）

| 指标 | 当前值 | 说明 |
|------|--------|------|
| 根目录 `.py` | **44 个** | 含 `__init__.py` + `核查报告.py` |
| `utils/` 模块 | **5 个** | `ledger_utils` / `pdf_utils` / `voucher_utils` / `report_utils` / `text_utils` |
| `bip_printer/` 模块 | **9 个** | `navigation` / `query` / `printing` / `printing_batch` / `printing_extract` / `printing_layout` / `models` / `constants` / `utils` |
| `tests/` 文件 | **49 个** | 967 个测试函数 |
| `dev/` 辅助脚本 | **4 个** | `gen_payment_ledgers` / `run_ledger_only` / `verify_e2e` / `verify_outputs` |
| `scripts/` 工具 | **3 个** | `build_exe` / `bundle_browser` / `ci_check` |
| 根脚本总行数 | **~21,700 行** | |
| 测试总行数 | **~11,000 行** | |
| 台账总条数 | **198 条** | `paymentAccount/` 目录 |

---

## 三、活跃模块清单

### 3.1 平台调度层

| 文件 | 功能 | 状态 |
|------|------|------|
| `run_platform.py` | 配置驱动平台入口，7 stage，含断点续跑+CI | ✅ |
| `platform.toml` | 唯一真相源配置：stage 顺序、启用/禁用 | ✅ |
| `config.py` | 统一配置加载，12 脚本路径收口 | ✅ |
| `main.py` | FSSC 主入口，CLI 参数解析 | ✅ |

### 3.2 FSSC 主流水线（22 个核心模块）

| 模块 | 功能 | 行数 |
|------|------|------|
| `orchestrator.py` | 6步流水线协调器 | 729 |
| `auth.py` | SSO 登录 + ddddocr 验证码识别 | 820 |
| `data_extractor.py` | 34列数据提取 | 674 |
| `browser_manager.py` | Playwright 浏览器生命周期管理 | — |
| `filter.py` | 筛选条件设置 | 594 |
| `print_worker.py` | 审批表打印 | 852 |
| `worker_agent.py` | 单条记录完整流水线 | 573 |
| `ledger_export.py` | 台账导出Excel | 564 |
| `reconciliation.py` | 对账引擎 | — |
| `status_tracker.py` | 断点续跑状态追踪 | — |
| `attachment_manager.py` | 附件/发票下载 | — |
| `pdf_merger.py` | PDF 合并 | — |
| `application_exporter.py` | 申请单导出 | — |
| `print_detail.py` | 详情页操作 | — |
| `page_utils.py` | 页面操作容错工具 | — |
| `selectors.py` | CSS 选择器配置 | — |
| `navigator.py` | 门户导航 | — |
| `audit_log.py` | JSONL 审计日志 | — |
| `logger.py` | 日志工具 | — |
| `alert.py` | 企业微信告警 | — |
| `api_client.py` | API 客户端（后备） | — |
| `api_analyzer.py` | API 拦截分析 | — |

### 3.3 BIP 凭证子系统

| 模块 | 功能 | 行数 |
|------|------|------|
| `bip_match_v2.py` | V2 匹配引擎（4级递进+金额校验） | 886 |
| `bip_print_final.py` | 凭证打印生产版（已模块化） | ~152 |
| `bip_export_vouchers.py` | 凭证导出 | 614 |
| `voucher_cutter.py` | 凭证PDF裁切+信息提取 | 706 |
| `voucher_linker.py` | 4维验证+台账更新 | 558 |
| `batch_export_v5.py` | V5 批量导出 | 725 |
| `gen_combined_payment_ledger.py` | 合并台账生成 | — |

`bip_printer/` 模块化拆分（原 `bip_print_final.py` 3,478 行）：

| 模块 | 职责 |
|------|------|
| `navigation.py` | 智能导航+菜单定位 |
| `query.py` | 凭证搜索+frame定位 |
| `printing.py` | PDF打印核心逻辑 |
| `printing_batch.py` | 批量打印 |
| `printing_extract.py` | 凭证提取 |
| `printing_layout.py` | 打印布局 |
| `models.py` | 数据模型 |
| `constants.py` | 常量定义 |
| `utils.py` | 工具函数 |

### 3.4 银行回单匹配子系统

| 模块 | 功能 | 行数 |
|------|------|------|
| `match_engine.py` | 五维加权评分引擎（金额30+日期25+收款人25+收款账号10+汇出账号10） | 947 |
| `match_and_verify.py` | 匹配+核对+分类输出流水线 | 732 |
| `receipt_cutter.py` | 回单按金额精准裁切（平安/建行/中行） | 1,049 |
| `receipt_extractor.py` | tkinter GUI 回单裁切工具 | — |
| `ledger_reader.py` | 台账统一读取 | — |

### 3.5 ABC 三系统联动合并

| 模块 | 功能 | 行数 |
|------|------|------|
| `merge_abc.py` | ABC三系统联动合并，6级排序 | 1,171 |
| `verify_abc.py` | 一对一核实（金额/收款人/顺序） | 534 |
| `fix_vouchers_and_receipts.py` | 补凭证+回单去重+中行筛选 | 537 |
| `核查报告.py` | PDF与台账一致性核查 | — |

### 3.6 共享工具库

| 模块 | 功能 |
|------|------|
| `utils/ledger_utils.py` | 台账读取/金额转换/`to_float` 唯一真源 |
| `utils/pdf_utils.py` | PDF合并/拆分/裁切工具 |
| `utils/voucher_utils.py` | 凭证号归一化/查找/`find_voucher_pdf` |
| `utils/report_utils.py` | Excel报告生成/颜色样式工具 |
| `utils/text_utils.py` | 文本清洗/文件名安全化工具 |

### 3.7 辅助模块

| 模块 | 功能 |
|------|------|
| `encrypt_credentials.py` | 凭据加密 |
| `secrets_manager.py` | 密钥管理 |
| `company_codes.json` | 公司代码→项目名映射 |
| `run_bip_print.bat` / `run_batch.sh` | BIP 打印调度脚本 |

---

## 四、平台化整改成果（B路线 — 全部完成）

| 阶段 | 状态 | 关键产出 |
|------|------|---------|
| 0.1 统一 BIP 真源为 V2 | ✅ | V1 归档，7 脚本改读 V2 |
| 0.2 修 ledger_reader 路径 | ✅ | `paymentAccount/`，缺失即 raise |
| 0.3 删硬编码密码 | ✅ | 缺失即 raise，非默认值 |
| 0.4 可复现 pytest 环境 | ✅ | 受管 venv，445→845→967 passed |
| 0.5 平台入口骨架 | ✅ | `run_platform.py` + `platform.toml` |
| 1.1 utils/* 提拔为共享内核 | ✅ | `to_float`/`normalize_voucher_no` 统一 |
| 1.2 离线管线告警+进度 | ✅ | `SyncAlertProxy` + `print_dashboard` |
| 1.3 api_client 重试+并发 | ✅ | 5xx 重试，`asyncio.Semaphore` 并发 |
| 2.1 真实核查报告 | ✅ | 假报告(print)→真实生成器 |
| 2.2 配置驱动 | ✅ | 12 脚本路径收口到 `config.py` |
| 2.3 幂等+断点续跑 | ✅ | `--resume`/`--reset-state`/checkpoint |
| 2.4 本地 CI | ✅ | `--ci` 5 项检查 + 文档标注 |
| 3 诚实归档 | ✅ | 9 个无引用脚本归档 |
| 4 模块化重构 | ✅ | `bip_print_final.py` 3,478→152行，拆为9模块 |
| 4 全面审查修复 | ✅ | P0-P2 共 9 项全部修复 |

---

## 五、测试覆盖

| 指标 | 当前值 |
|------|--------|
| 测试文件 | **49 个** |
| 测试函数 | **967 个** |
| 覆盖模块 | 所有核心模块 |
| 裸 except | **0** |
| 硬编码凭据 | **0** |

| 测试文件 | 被测模块 |
|---------|---------|
| test_match_engine.py | match_engine |
| test_reconciliation.py | reconciliation |
| test_receipt_cutter.py | receipt_cutter |
| test_merge_abc.py | merge_abc |
| test_verify_abc.py | verify_abc |
| test_fix_vouchers_and_receipts.py | fix_vouchers_and_receipts |
| test_bip_match_v2.py | bip_match_v2 |
| test_bip_print_final.py | bip_print_final |
| test_bip_printer.py | bip_printer/* |
| test_bip_printer_class.py | BIPPrinter 类 |
| test_utils.py | utils/* |
| test_ledger_utils.py | ledger_utils |
| test_pdf_utils.py | pdf_utils |
| test_voucher_utils.py | voucher_utils |
| test_text_utils.py | text_utils |
| test_report_utils.py | report_utils |
| test_run_platform.py | run_platform |
| test_secrets_manager.py | secrets_manager |
| test_config.py | config |
| test_ci_check.py | ci_check |
| test_audit_report.py | audit_report |
| test_batch_export_v5.py | batch_export_v5 |
| test_gen_combined_payment_ledger.py | gen_combined_payment_ledger |
| test_receipt_extractor_gui.py | receipt_extractor_gui |
| ...（其余 25 个） | 覆盖 FSSC 核心模块 |

---

## 六、ABC 三系统联动合并成果

### 6.1 系统定义

| 系统 | 来源 | 内容 |
|------|------|------|
| **A** | FSSC平台 | 附件、审批表、发票、合同 |
| **B** | BIP财务云 | 记账凭证PDF |
| **C** | 银行系统 | 银行回单PDF |

### 6.2 6级页面排序

```
P1: 凭证(B) → P2: 银行回单(C) → P3: 付款单(A) → P4: 发票(A) → P5: 其他附件(A) → P6: 审批流程(A)
```

### 6.3 运行结果（2026-07-17）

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

## 七、已知问题与风险

### 7.1 需关注（不影响功能）

| 问题 | 位置 | 严重程度 | 建议 |
|------|------|---------|------|
| 商业OCR TODO | `auth.py:646` | ⚠️ 低 | ddddocr当前工作正常，可待需要时升级 |
| 超长文件 | `merge_abc.py` (1,171行)、`receipt_cutter.py` (1,049行)、`match_engine.py` (947行) | ⚠️ 低 | 建议拆分至500行以内 |
| `output/` 治理 | 历史产物堆积 | ⚠️ 低 | 定期归档清理 |

### 7.2 已解决（历史问题）

| 问题 | 修复文件 | 修复日期 |
|------|---------|---------|
| sourceDocumentNum匹配失败 | `data_extractor.py`, `print_detail.py` | 2026-07-13 |
| BIP验证码识别 | `bip_print_final.py` | 2026-07-13 |
| BIP导航/搜索/弹窗 | `bip_print_final.py` | 2026-07-13 |
| 跨账簿匹配失败 | `bip_match_v2.py` | 2026-07-13 |
| 凭证号错误(26%) | `bip_match_v2.py` V2引擎 | 2026-07-16 |
| V1/V2双工作流冲突 | 全局统一为V2 | 2026-07-17 |
| 硬编码密码默认值 | 3个脚本 | 2026-07-17 |
| 假报告(核查报告) | 重写为真实生成器 | 2026-07-17 |
| ledger_reader 静默失败 | 改为 raise | 2026-07-17 |
| `bip_print_final.py` 超长(3,478行) | 拆为9模块 | 2026-07-18 |
| navigation.py JS 重复声明 | P0修复 | 2026-07-18 |
| voucher_utils.py 硬编码路径 | 改读 config | 2026-07-18 |

---

## 八、维护建议

1. **定期运行测试**: `pytest` 或 `python run_platform.py --doctor` 确保 967 个测试持续通过
2. **清理 output 目录**: 定期归档旧输出，避免磁盘占用过大
3. **更新 selectors.py**: FSSC/BIP 平台 UI 升级时同步更新
4. **扩展银行回单格式**: 新增银行类型时扩展 `receipt_cutter.py`
5. **超长文件拆分**: `merge_abc.py` / `receipt_cutter.py` / `match_engine.py` 可进一步拆分

---

## 九、平台入口常用命令

```bash
python run_platform.py --list              # 列出所有 stage
python run_platform.py --stage all         # 跑全部启用 stage
python run_platform.py --stage all --resume  # 断点续跑
python run_platform.py --doctor            # 只跑 pytest
python run_platform.py --ci                # 完整 CI（pytest+护栏+文档）
python run_platform.py --ci-no-test        # CI 跳过 pytest（快速）
python run_platform.py --reset-state       # 清除进度状态
```

---

## 十、交付物确认

| 交付物 | 状态 |
|--------|------|
| `output/最终合并PDF_20260717/` | ✅ 198个合并PDF |
| `output/最终合并PDF_20260717/最终核对台账_20260717.xlsx` | ✅ |
| `SPEC.md` v2.0 | ✅ 已更新 |
| `使用说明.md` v2.1 | ✅ 已更新 |
| `当前进度.md` | ✅ 唯一真相源 |
| `platform.toml` | ✅ 配置驱动 |

---

*报告生成日期: 2026-07-31*
*下次建议检查: 新功能开发前或平台升级后*
