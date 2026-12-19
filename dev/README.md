# 开发与调试脚本

此目录存放开发/排查/验证/打包辅助脚本，生产运行与测试均不依赖本目录。
2026-12-19 迭代 6 整理：一次性历史排查脚本已移入 `_归档/`，根目录只保留仍被现行文档/测试引用或可复用的工具。

## 根目录保留（按用途）

### 调试与排障
- `analyze_debug.py` + `run_analyze_debug.bat`：DEBUG 采集结果分析器（`debug_trace.py` / `input_vat_ledger.py` 配套）
- `probe_invoice_fields.py` + `run_probe_invoice_fields.bat`：详情页发票明细 DOM 结构探针（平台改版核对用）
- `salary_check_runner.py` + `run_input_vat_salary_check.bat`：薪酬付款单定向验证入口
- `rebuild_input_vat_ledger.py` + `run_rebuild_input_vat_ledger.bat`：从 DEBUG dump 离线重算台账
- `drive_exe_login.py`、`probe_exe_login.ps1`：EXE 登录链路排障辅助（2026-12 新增，待随 v4.0 统一提交）

### 凭据与加密
- `update_credentials.py` / `update_credentials.bat`：交互式更新 `.env` 登录凭据（本机文件；因 `.gitignore` 的 `*_credentials.*` 规则未入库）
- `do_encrypt.bat`、`do_verify_encrypt.bat` + `verify_encrypt.py`：凭据加密与解密回验

### 测试与交付验证
- `make_sample_receipts.py`：重建掩码样例回单 fixtures（`tests/test_match_engine` 依赖）
- `smoke_test_exe.py` + `run_smoke_test.bat`：付款单下载工具 exe 黑盒冒烟
- `smoke_input_vat_exe.py` + `run_smoke_input_vat_exe.bat`：进项抵扣对账工具 exe 冒烟
- `accept_package.py` + `run_accept_package.bat`：交付包完整性验收
- `run_pytest_all.bat`、`run_owner_rent_tests.bat`、`run_test_receipt_matcher.bat`、`run_input_vat_tests.bat`：pytest 快捷入口
- `run_pyflakes.py`、`scan_escape_hazard.py` + `run_scan_escape.bat`：静态检查

### 打包辅助
- `rebuild_download_tool.bat`、`run_build_input_vat_tool.bat`、`run_build_owner_rent.bat`：调用 `scripts/build_*_tool.py`

## _归档/（2026-12-19 归档）

一次性历史排查/验证/对比脚本 61 个（34 个 `.py` + 27 个 `.bat`），保留可追溯。
- `.py` 需要时可按项目根为 cwd 直接调用（部分含历史硬编码路径，未必可直接运行）
- 归档 `.bat` 保留原始内容，其中的 `%~dp0..` / `dev\xxx.py` 相对路径未改写，仅作历史参考
- 分类明细与保留理由见 `优化迭代计划/进展/2026-12-19_迭代6-FSSC-dev归档与文档同步.md`

## 注意事项

- 这些脚本依赖特定的平台状态和认证信息，离线无法运行
- 部分脚本含硬编码路径，仅适用于开发环境
- 归档/清理前请先确认 git 历史与现行文档引用
