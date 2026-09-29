@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" input_vat_ledger.py --date-start 2026-09-01 --limit 2 --debug-run --debug --headless > output\input_vat_ledger_dev\smoke_run.log 2>&1
echo EXIT_CODE=%ERRORLEVEL% >> output\input_vat_ledger_dev\smoke_run.log
