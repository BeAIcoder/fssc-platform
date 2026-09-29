@echo off
cd /d "%~dp0"
set /p DBG=Enable debug collection? [y/N]:
if /i "%DBG%"=="y" (
  ".venv\Scripts\python.exe" input_vat_ledger.py --date-start 2026-09-01 --debug-run
) else (
  ".venv\Scripts\python.exe" input_vat_ledger.py --date-start 2026-09-01
)
pause
