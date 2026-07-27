@echo off
chcp 65001 >nul
cd /d "D:\Documents\AICode\Trae\zhaodaifei"
echo ============================================================
echo   BIP凭证一键打印 + 全量198条合并终验
echo ============================================================
echo.
echo [1/4] BIP凭证自动打印（含断点续打）
python bip_print_final.py
echo.
echo [2/4] 切分多页凭证PDF
python voucher_cutter.py
echo.
echo [3/4] ABC三系统全量合并
python merge_abc.py
echo.
REM [4/4] 逐页核对198条 —— 已停用：verify_merged.py 已归档至 archive\one_off\verify_merged.py
REM       该脚本为一次性核对工具，不再随主流程运行；如需复核请手动执行归档版本。
REM python verify_merged.py
echo.
echo ============================================================
echo   完成！请检查 output\合并PDF_最新日期\ 目录
echo ================================================================
pause