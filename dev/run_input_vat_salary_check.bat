@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" dev\salary_check_runner.py > output\input_vat_ledger_dev\salary_check.log 2>&1
echo EXIT_CODE=%ERRORLEVEL% >> output\input_vat_ledger_dev\salary_check.log
