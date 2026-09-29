@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" input_vat_ledger.py --date-start 2026-09-01 --skip-pool --limit 5 --debug-run > output\input_vat_ledger_dev\supp_check.log 2>&1
echo EXIT_CODE=%ERRORLEVEL% >> output\input_vat_ledger_dev\supp_check.log
