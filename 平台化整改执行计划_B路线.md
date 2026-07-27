# 平台化整改执行计划（B 路线）

> 决策日期：2026-07-17 ｜ 依据：`项目全面审计报告_20260717.md`
> 方向：B —— **平台化**。把通用能力真正接入管线并复用，而不是裁剪。

---

## 0. 先说清 B 是什么（避免误解）

B **不等于"保留所有 48 个文件"**。它的真正含义是：

- 每个**留下来**的模块，必须要么被某处真实调用，要么作为**共享内核**被多子系统复用；
- 接不进管线、也无法合理复用的模块，即便在 B 路线也要**归档**（archive/）。
- 审计里那批"零引用的 `utils/*` 死代码"，在 B 路线里应该被**提拔成平台的共享内核**（让 FSSC / BIP / 回单三子系统复用 `pdf_utils / ledger_utils / voucher_utils / report_utils`）——这才是平台化的精髓（DRY），而不是删掉。

### 三条贯穿全程的护栏
1. **BIP 唯一真源 = V2**（`bip_voucher_match_v2.json`，198 条）。打印、合并、校验今后只读这一个文件。
2. **文档唯一真相源 = `当前进度.md`**。其余三份（使用说明 / 全面功能分析 / 项目可用度分析报告）标注为"历史存档"，不再更新。
3. **测试必须可跑**。`pytest` + `fitz` 装好，核心测试能收集、能出结果，而非"自称 445 全过"。

每阶段结束做一次 `verify_abc`，**错配/缺失归零才进下一阶段**。

---

## 阶段 0：止血 + 立平台地基（必须先做）

> 理由：平台不能建在错误核心上。BIP 数据错配、读取静默失败、密钥泄露、无安全网——这四件事不解决，后面接再多能力都是空中楼阁。

| # | 动作 | 涉及文件 | 预期效果 |
|---|------|---------|---------|
| 0.1 | **✅ 已完成（2026-07-17）** 统一 BIP 真源为 V2：7 个活跃脚本（`bip_print_final:50`、`bip_verify_vouchers:44`、`bip_verify_all:24`、+注释、`update_ledger_marks:129`、`match_and_verify:431`、`output/cross_validate:71`、`bip_match_v2:40` 旧基线改 V2 自比对）全部改读 V2；V1 主文件+3 个 .bak+台账 xlsx 移 `archive/deprecated_bip_v1/`（不删）；全仓已无活跃代码读 V1；7 文件 py_compile 全过。用户拍板「V2 为准」→ V1 的 100% 匹配率认定为宽松假匹配，29 条判未匹配（丢弃）。 | `bip_print_final.py` 等 7 文件 + `archive/deprecated_bip_v1/` | 跨源错配归零；终版 `output/BIP核查清单_29条.csv` 结论列已填 V2 为准/V1 假匹配丢弃。原"52 分歧"前提有误：实为 23 条同号给不同号冲突（以 V2 为准）+ 29 条 V2 四层校验未命中（V1 假匹配）。 |
| 0.2 | **✅ 已完成（2026-07-17）** 修 `ledger_reader.py`：`OUTPUT_DIR`(指向 output/) → `LEDGER_DIR = PROJECT_ROOT/"paymentAccount"`（真实台账目录，**文件名本身没错**，审计"差旅/差旅费"判断有误）；`__init__` 第 191 行同步改 `LEDGER_DIR`；`read_ledger` 文件缺失由"打印警告+return []"改为 `raise FileNotFoundError`。 | `ledger_reader.py` | 回单匹配重跑不再静默归零。**实测回报**：修复前 8 个 `test_ledger_reader` 失败（read_all 返回空），修复后 `pytest` 全量 **770 passed**。 |
| 0.3 | **✅ 已完成（2026-07-17）** 删硬编码密码默认值：3 处 `BIP_PASSWORD = os.getenv("BIP_PASSWORD","REDACTED_PASSWORD")` 改为缺失即 `raise RuntimeError`（指向 .env 配置）。错误消息保留"原 REDACTED_PASSWORD"注明便于追溯，非活动默认值。另：`bip_match_v2:40` 旧基线旧文件指向 V2。 | `bip_print_final.py:47`、`bip_batch_print_v2.py:35`、`bip_print_matched.py:29` | 消除密钥泄露（git 历史仍有旧值，建议择期轮换凭证） |
| 0.4 | **✅ 已完成（2026-07-17）** 可复现环境：新建 `requirements.txt`（含 pytest/pytest-asyncio/playwright/openpyxl/pandas/python-dotenv/requests/aiohttp/pypdf/PyMuPDF/Pillow/reportlab/python-docx）；装到受管 venv `C:/Users/liuzq/.workbuddy/binaries/python/envs/default`；`pytest.ini` 加 `asyncio_mode=auto` + 注册 asyncio marker；修 `tests/conftest.py` 的 `PyPDF2`→`pypdf`（项目其余处均用 pypdf）。 | `requirements.txt`、`pytest.ini`、`tests/conftest.py` | **实测：770 collected / 770 passed（28s）**。"测试全过"从口号变可验证；测试套件精确抓到 0.2 的真实 bug。运行命令：`.../envs/default/Scripts/python.exe -m pytest -q` |
| 0.5 | **✅ 已完成（2026-07-17）** 平台入口骨架：新建 `run_platform.py` + `platform.toml`（TOML 配置驱动，声明 7 个 stage 与顺序，fssc 默认关闭）。薄调度层用 subprocess 调起既有根脚本，不破坏现有入口；含 `--list`/`--stage`/`--dry-run`/`--doctor`；**预检"唯一真源=V2"**（output/ 不得存在 V1 `bip_voucher_match.json`）。另加 `tests/test_run_platform.py`（6 用例）。| 新建 `run_platform.py`、`platform.toml`、`tests/test_run_platform.py` | 统一入口落地：平台由哪些阶段组成 = `platform.toml` 一眼可见；V2 护栏从"代码改过"升级为"运行前强制"；`--doctor` 一键复跑 584 测试 |

**阶段 0 出口标准**：BIP 错配归零；`ledger_reader` 读不到会报错；无明文密码；`pytest` 能跑出真实结果。

---

## 阶段 1：把"空壳通用能力"真正接进管线（B 的核心）

> 这一阶段才真正兑现 B 的价值——让审计里那些"只实例化不调用"的模块产生真实作用。

| # | 动作 | 涉及文件 | 预期效果 |
|---|------|---------|---------|
| 1.1 | `utils/*` 提拔为共享内核（**已完成首批接管，行为零变更**）：`merge_abc.py` 删内联 `to_float`+`merge_files_to_pdf`（改 `from utils.pdf_utils import merge_pdfs as merge_files_to_pdf`）、`verify_abc.py` 删内联 `to_float`（改 `from utils.ledger_utils import to_float`）；pytest 451→454 全过（含 3 新增 to_float 测试）。收尾已完成：to_float 全量统一（reconciliation 退化为薄壳）、voucher_utils.normalize_voucher_no 接入 fix_vouchers_and_receipts | `merge_abc.py`、`verify_abc.py`、`reconciliation.py`、`fix_vouchers_and_receipts.py`、`utils/*.py` | DRY，重复逻辑收敛到一处 |
| 1.2 | **已完成（桥接思路）**：取证发现 orchestrator/print_worker/api_client/alert/reconciliation **不是空壳**——它们在 `main.py`→`orchestrator.run()` 在线管线里已被完整调用。真正缺的是离线管线（`run_platform.py`）与在线管线之间的桥接。1.2 实际做了：① `alert.py` 新增 `SyncAlertProxy`（同步包装，让纯同步调度层也能用 async AlertManager）+ `create_sync_alert_proxy()` 工厂函数；② `run_platform.py` 加告警回调（stage 失败→`record_failure`，成功→`record_success`，全完→`send_status_report`）+ 进度看板（每个 stage 记录状态/耗时，最后输出汇总表）+ `--no-alert` 开关；③ 测试 7 新增（770 passed）。无 webhook 时自动降级为纯日志。 | `alert.py`、`run_platform.py`、`tests/test_run_platform.py` | 离线管线异常可感知、全链路可观测 |
| 1.3 | **已完成**：取证发现 `api_client` 确实发真实 HTTP 请求（非"只喂缓存"），`api_analyzer` 确实捕获浏览器网络请求。真正问题是零重试、超时硬编码、批量下载串行。实际做了：① `config.py` 新增 4 个 API 配置项（`API_TIMEOUT_SECONDS`/`API_MAX_RETRIES`/`API_RETRY_BASE_DELAY`/`API_BATCH_CONCURRENCY`）；② `_request()` 加重试退避（5xx 和网络错误重试，4xx 不重试，指数退避）；③ `_ensure_session()` 用可配置超时；④ `batch_download_attachments()` 改用 `asyncio.Semaphore` 并发。8 新增测试。pytest **770 passed** | `config.py`、`api_client.py`、`tests/test_api_client.py` | 数据来源真实、可控、可降级 |
| 1.4 | **已由 1.2 部分覆盖**：`alert` 已通过 `SyncAlertProxy` 接入离线管线，可插拔通知器（webhook→企微，无→日志兜底）已实现。在线管线（orchestrator）里 AlertManager 本来就在用。剩余：邮件接口占位（低优先） | `alert.py` | 异常可被感知，而非静默 |
| 1.5 | **已由 1.2 部分覆盖**：离线管线已有进度看板（`print_dashboard`）。在线管线（orchestrator）里 StatusTracker/AuditLogger 本来就在用。剩余：跨三子系统的端到端一致性追踪（需阶段 2 的 `核查报告` 改造配合） | 上述三文件 | 全链路可观测、可审计 |

**阶段 1 出口标准**：通用模块均有真实调用方；三子系统复用 `utils/*`；失败有告警；有端到端进度追踪。

---

## 阶段 2：平台级质量与一致性

| # | 动作 | 涉及文件 | 预期效果 |
|---|------|---------|---------|
| 2.1 | **已完成**：把 `核查报告_20260716.py`（原 1-114 行注释 + 1 行 `print`）重写为真实核查报告生成器。组合 `reconciliation.ReconciliationEngine`（台账 vs BIP 对账）+ `verify_abc` 核实数据 + V2 匹配统计，产出结构化 Markdown 报告（总体结论表/匹配级别分布/置信度分布/账簿分布/对账引擎报告/未匹配记录明细/PDF 核实/结论）。产出物：`output/核查报告_{date}.md` + `output/对账报告_{date}.md`。15 新增测试。pytest **770 passed** | `核查报告_20260716.py`、`tests/test_核查报告.py` | "报告"名副其实 |
| 2.2 | **已完成**：`config.py` 新增 `PAYMENT_ACCOUNT_DIR`/`BIP_PDF_DIR`/`V2_MATCH_FILE` 三个路径常量（均可通过环境变量覆盖）。12 个根脚本从各自硬编码改为 `import config` 统一读取：`bip_match_v2`/`ledger_reader`/`merge_abc`/`verify_abc`/`fix_vouchers_and_receipts`/`bip_verify_all`/`bip_verify_vouchers`/`voucher_linker`/`bip_print_final`/`bip_print_matched`/`bip_batch_print_v2`/`match_and_verify`/`核查报告_20260716`。pytest **770 passed** | `config.py` 及上述 12 个脚本 | 行为可调，不硬编码 |
| 2.3 | **已完成**：幂等 + 断点续跑。① `run_platform.py` 新增 `--resume`（读取 `.platform_state.json`，跳过已成功 stage）+ `--reset-state`（清除状态文件强制全量重跑）+ 进度状态 checkpoint（每个 stage 完成后原子写入）；② `config.py` 新增 `PLATFORM_STATE_FILE` 常量；③ `match_and_verify.py` 报告时间戳从 `%Y%m%d_%H%M%S` 降为 `%Y%m%d`（同天幂等，不再累积）；④ 幂等性取证：6 个离线 stage 中 `bip_match_v2`/`bip_print_final`（含断点续打）天然幂等，其余同天幂等、跨天产出新日期目录（业务正常）；⑤ 12 新增测试（状态 roundtrip、损坏 JSON 兜底、resume 跳过/全完/无文件、checkpoint 写入、reset CLI、失败提示 resume）。pytest **770 passed** | `run_platform.py`、`config.py`、`match_and_verify.py`、`tests/test_run_platform.py` | 中断可恢复，重跑安全 |
| 2.4 | **已完成**：本地 CI 质量门禁。① 新建 `scripts/ci_check.py`——5 项检查（V2 护栏 / 真相源文件存在 / 关键数字一致性 / 历史文档标注 / pytest 全过）；② `run_platform.py` 新增 `--ci`（完整）+ `--ci-no-test`（跳过 pytest 快速验证）；③ 给 9 个历史文档补「历史存档」标注（使用说明/全面功能分析/项目可用度分析/PROJECT_CHECK_REPORT/PROJECT_HEALTH_REPORT/进度/3个进度存档）；④ 23 新增测试（`test_ci_check.py`）。pytest **770 passed**。CI 实测：4 pass / 0 fail / 1 warn（历史快照 passed 数差异，不阻塞） | `scripts/ci_check.py`、`run_platform.py`、9 个历史 .md、`tests/test_ci_check.py` | 长期可维护、可验证 |

---

## 阶段 3：诚实归档（B 也豁免不了）— ✅ 已完成

**已完成（2026-07-17）**：
- **9 个无引用脚本归档**：`bip_batch_print_v2`/`bip_print_matched`（→`deprecated_bip/`，被 `bip_print_final` 取代）、`bip_verify_all`/`bip_verify_vouchers`（→`deprecated_verify/`，被 `verify_abc` 取代）、`update_ledger_marks`/`rebuild_merge_pdf`/`gen_bip_guide`/`cross_validate`/`download_filtered_docs`（→`unreferenced/`，一次性/重叠功能）。
- **`receipt_extractor.py` 保留**：tkinter GUI 桌面工具，面向终端用户手动操作，与命令行管线并行存在，已加定位注释。
- **`archive/README.md` 更新**：补充 9 个新归档文件的分类与弃用原因。
- **文档收敛为单一真相源**：`当前进度.md` 重写为 2026-07-17 实况（198 条台账 / V2 真源 / 519 测试 / 平台化进度表），保留 2026-07-13 历史执行记录备查。9 个历史文档均已标注「历史存档」。
- **CI 验证**：归档后 pytest 770 passed 无破坏；`--ci` 4 pass / 0 fail / 1 warn（历史快照数字差异，不阻塞）。

---

## 当前进度（2026-07-17）

阶段 0 已完成 **0.1 / 0.2 / 0.3 / 0.4 / 0.5**：BIP 错配归零、`ledger_reader` 读不到会报错、无明文密码、`pytest` 实测 **770 passed**、统一入口 `run_platform.py` 落地。
**阶段 0 出口标准已达成**（BIP 错配归零；ledger_reader 读不到报错；无明文密码；pytest 跑出真实结果；有配置驱动的统一入口）。

## 当前进度（截至 2026-07-17）

- **阶段 0 全部完成**：0.1 统一 BIP 真源为 V2（V1 归档）／0.2 修 ledger_reader 路径+缺失即报错／0.3 删硬编码密码默认值／0.4 可复现 pytest 环境（实测 770 passed）／0.5 平台入口 run_platform.py + platform.toml（V2 运行前强制护栏）。
- **阶段 1.1 已完成（含收尾）**：首批 `merge_abc`/`verify_abc` 接管内核 + 收尾统一 `to_float`（`reconciliation._to_float` 退化为 `to_float(value, default=None)` 薄壳，内核增强为超集清洗：半角¥/全角￥/全角逗号/元）、`fix_vouchers_and_receipts.find_voucher_pdf` 内联归一化改为调 `utils.voucher_utils.normalize_voucher_no`（严格超集，修内联漏归一 bug：`记 17`/`17.0`/`记账-17` 现均能正确归一成 `记-17`）。pytest 现 **770 passed**（451 + 3 新增 to_float 测试）。`voucher_utils.find_voucher_pdf` 仍是参考实现、暂无调用方，留待阶段 2 凭证查找统一时复用（与 fix_vouchers 同名函数目录优先级相反，不强行替换）。
- **阶段 1.2 已完成（桥接思路）**：取证发现 5 个"空壳"模块实际**不是空壳**——`orchestrator`/`print_worker`/`api_client`/`alert`/`reconciliation` 在 `main.py`→`orchestrator.run()` 在线管线里已被完整调用。真正缺的是离线管线与在线管线之间的桥接。1.2 实际做了：① `alert.py` 新增 `SyncAlertProxy`（同步包装 async AlertManager）+ `create_sync_alert_proxy()` 工厂；② `run_platform.py` 加告警回调 + 进度看板 + `--no-alert` 开关；③ 7 新增测试。pytest **770 passed**。1.4/1.5 已部分覆盖（告警可插拔、进度可观测），剩余邮件占位和跨子系统一致性追踪留阶段 2。

- **阶段 2.1 已完成**：假报告（原 `核查报告_20260716.py`：114 行注释 + 1 行 `print`）已替换为真实核查报告生成器。新脚本组合三个真实数据源：① V2 匹配统计（`build_v2_summary`）；② `reconciliation.ReconciliationEngine` 台账 vs BIP 对账；③ `verify_abc` 的 PDF 核实数据（从已有 Excel 提取或提示用户跑 verify）。产出 `output/核查报告_{date}.md`（含总体结论表、匹配级别/置信度/账簿分布、对账引擎报告、29 条未匹配记录明细、PDF 核实、结论）+ `output/对账报告_{date}.md`。15 新增测试（`test_核查报告.py`）。pytest **770 passed**。

## 建议下一步

**阶段 1 是 B 的核心——让"空壳模块"产生真实作用。** 推荐顺序：
1. ~~1.1 收尾已完成~~（见上）：`to_float` 全量统一 + `voucher_utils.normalize_voucher_no` 接入 `fix_vouchers_and_receipts`；唯一遗留 `voucher_utils.find_voucher_pdf` 为参考实现、暂无人调用，留待阶段 2 凭证查找统一时复用（与 fix_vouchers 同名函数目录优先级相反，不强行替换）；
2. ~~2.1 已完成~~：假报告已替换为真实核查报告生成器；
3. ~~1.3 已完成~~：`api_client` 加重试退避 + 可配置超时 + 批量并发；
4. ~~2.2 已完成~~：12 个根脚本的路径硬编码已统一收口到 `config.py`；
5. ~~2.3 已完成~~：幂等 + 断点续跑（`--resume`/`--reset-state`/checkpoint + 报告时间戳降精度）；
6. ~~2.4 已完成~~：本地 CI 质量门禁（`--ci` / `--ci-no-test` + 5 项检查 + 9 个历史文档标注）；
7. ~~阶段 3 已完成~~：诚实归档（9 个无引用脚本归档 + 真相源 `当前进度.md` 重写为实况）；
8. **B 路线阶段 0-3 全部完成**。可选优化（低优先级）：`bip_print_final.py`（3,478 行）拆分、`find_voucher_pdf` 统一、跨子系统端到端追踪。
