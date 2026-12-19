# 项目健康报告 — FSSC财务自动化平台

> **历史存档**: 本文件为检查时点快照（每次检查轮整篇重写，最新数字以各轮 `*_BUGFIX.md` 为准），唯一真相源见 `当前进度.md`
> **项目**: FSSC财务自动化平台 — FSSC+BIP+回单 三系统联动自动化（业主租金台账 / 付款单下载 / 进项抵扣对账 三工具 + BIP 打印平台）
> **版本**: v3.9（`config.APP_VERSION`）
> **检查日期**: 2026-10-29（本轮重写，替换 2026-07-31 v2.2 旧版——旧版项目名「做妖审计资料合并工具」与规模数据均已过时）
> **最新轮次**: 2026-12-06 dist 三工具运行问题修复（`2026-12-06_BUGFIX.md`）：三个 exe 全部重打，旧版留 `.bak_20261206_2132`；全量 1713 passed/14 skipped；Word 附件转换、附件保全、分页兜底、验证码 5s 回退、进项窗口外可见性已落地。交付物时间/大小以本轮报告与 `当前进度.md` 为准。
> **真相源**: `当前进度.md`
> **对应轮次报告**: `2026-12-06_BUGFIX.md`（当前）；`2026-10-29_0144_BUGFIX.md`（本快照原轮次）

---

## 一、总体评估

| 维度 | 评分 | 说明 |
|------|------|------|
| 架构设计 | 9.0/10 | 平台化调度（run_platform + platform.toml）+ 三工具各自独立，BIP 打印已模块化 |
| 代码质量 | 8.5/10 | 裸 except 清零、凭据 ENC 加密、10-08 全量脱敏（真实值外置 local_business.json） |
| 功能完整性 | 9.5/10 | 三工具生产使用中；进项抵扣五处根因修复（10-26/29）已落地并重打 exe |
| 测试覆盖 | 9.0/10 | **66 个测试文件 / 1647 个测试函数，1676 passed / 16 skipped / 0 failed（10-29 实跑）** |
| 文档完善度 | 8.5/10 | SPEC/使用说明/进度/注意事项齐全，真相源单一；本报告本轮重写消除漂移 |
| 代码整洁度 | 9.0/10 | utils 共享内核 7 模块，`open()` 统一 pathlib 风格，脱敏自检脚本+提交前钩子 |
| **综合评分** | **9.0/10** | **生产可用，维护状态良好** |

---

## 二、项目规模（2026-10-29 实测）

| 指标 | 当前值 | 说明 |
|------|--------|------|
| 根目录 `.py` | **56 个** | 三工具 + FSSC 主流水线 + BIP/回单子系统 |
| `utils/` 模块 | **7 个** | `ledger_utils` / `pdf_utils` / `voucher_utils` / `report_utils` / `text_utils` / `bank_parsers` / `page_classify` |
| `bip_printer/` 模块 | **9 个** | navigation / query / printing / printing_batch / printing_extract / printing_layout / models / constants / utils |
| `tests/` | **66 文件 / 1647 函数 / ~20,000 行** | pytest.ini 管辖，全量 61.7s 跑完 |
| `dev/` 辅助脚本 | **32 个**（2026-12-19 整理后：30 个跟踪 + 2 个本地忽略） | 打包辅助 / 验证 / 常用工具；另有 **61 个**一次性历史排查脚本已归档至 `dev/_归档/`（git mv 保留追溯） |
| `scripts/` 工具 | **8 个** | build_input_vat_tool / build_owner_rent_tool / build_download_tool / build_exe / bundle_browser / ci_check / check_desensitize / verify_input_vat_fix |
| 根脚本总行数 | **~32,300 行** | |
| 台账数据 | `paymentAccount/` 已清空 | 台账已外置业务档案区（不入库）；工具运行时按 config/local_business.json 定位 |

---

## 三、里程碑时间线（09-29 以来）

| 日期 | 事件 |
|------|------|
| 09-29 | 全历史脱敏重写完成（六轮 filter-repo 清账号/人名/税号/发票号），master 与远端同步 |
| 10-01 | 审查修复轮，pytest 1626 passed / 0 failed（f4c1f1c） |
| 10-08 | 真实值外置 `local_business.json`（8334a39）+ `open()` 统一 pathlib（bb174bf，18 文件零逻辑变更）+ 脱敏自检脚本与提交前钩子（c5924df） |
| 10-26/29 | **进项抵扣五处根因修复**（8580463）：红字销项专票混入闸门、金额三元组解析重写、候选优先级、坐标购销方判定、全链路金额校验；`download_tool_gui` 验证码弹窗放大+180s 超时；测试增至 1676 |
| 10-29 | 本轮：全面检查 + **三个 exe 对齐重打** + 本报告重写 |

---

## 四、交付物状态（10-29 02:03–02:05 重打，对齐 HEAD 8580463）

| 交付物 | 大小 | 构建时间 | 说明 |
|--------|------|---------|------|
| `dist/进项抵扣对账工具/进项抵扣对账工具.exe` | 87 MB | 10-29 02:03 | 含五处根因修复终版；browsers 1296MB 已整合离线可用；`.env`/`.secret.key`/`启动bat` 齐全；历史 exe 留有 `.bak_20260929` / `.bak_20261026_1505` 底 |
| `dist/业主租金台账工具/业主租金台账工具.exe` | 87 MB | 10-29 02:04 | 对齐脱敏后源码（收款方关键词改读 config 业务档案） |
| `dist/付款单下载工具/付款单下载工具.exe` | 135 MB | 10-29 02:05 | 对齐验证码弹窗改进（放大显示 + 180s 超时） |

- 重打方式：`python scripts/build_<tool>_tool.py`（venv 内执行，PyInstaller onefile + 浏览器整合 + .env/.secret.key 带出；只替换 exe，不触碰 logs/output/downloads 业务数据目录）
- dist 内 `.env` 与 `.secret.key` 为加密凭据件，**勿提交、勿外传**（每周备份机制已覆盖）

---

## 五、测试与质量基线

| 指标 | 当前值（2026-10-29） |
|------|---------------------|
| pytest | **1676 passed / 16 skipped / 0 failed**（61.7s） |
| py_compile | 全根目录 56 文件通过 |
| 裸 except / 硬编码凭据 | 0（08-04 十二维度审计以来持续保持） |
| 脱敏门禁 | `scripts/check_desensitize.py` + 提交前钩子（Mimosa git-gate） |

---

## 六、已知问题与建议

### 6.1 需关注（不阻塞使用）

| 事项 | 说明 | 建议 |
|------|------|------|
| GitHub filter-repo 前旧对象 | 重写前历史仍在 GitHub 仓库对象中 | 联系 GitHub Support 清理（总览待办 #2） |
| dist 旧 exe `.bak` 堆积 | `.bak_20260929`、`.bak_20261026_1505` 各 ~87-90MB | 确认无需回滚后删除 |
| `dev/` 历史排查脚本 | 2026-12-19 迭代 6 已整理：61 个一次性历史排查/验证脚本移入 `dev/_归档/`；根目录保留 30 个跟踪脚本 + 2 个本地 `update_credentials.*`（被 `.gitignore` 的 `*_credentials.*` 忽略，文档仍在引用） | 长期未用可从 `_归档/` 再清理；可考虑为 `update_credentials.*` 增 `.gitignore` 白名单例外 |
| 商业 OCR TODO | `auth.py` ddddocr 验证码识别 | 当前可用，待需要时升级 |

### 6.2 维护建议

1. 定期跑测试：`pytest` 或 `python run_platform.py --doctor`（当前基线 1676）
2. 平台 UI 升级时同步 `ui_selectors.py`
3. 新增银行回单格式时扩展 `receipt_cutter.py` / `utils/bank_parsers.py`
4. 改源码后重打 exe：`python scripts/build_<tool>_tool.py`（勿手工 PyInstaller，一键脚本保证浏览器整合与凭据带出）

---

## 七、平台入口常用命令

```bash
python run_platform.py --list              # 列出所有 stage
python run_platform.py --stage all         # 跑全部启用 stage
python run_platform.py --stage all --resume  # 断点续跑
python run_platform.py --doctor            # 只跑 pytest
python run_platform.py --ci                # 完整 CI（pytest+护栏+文档）
```

---

*报告生成日期: 2026-10-29 02:10（替换 2026-07-31 旧版；规模/评分/交付物均按当日实测）*
*下次建议检查: 新功能开发前或平台升级后*
