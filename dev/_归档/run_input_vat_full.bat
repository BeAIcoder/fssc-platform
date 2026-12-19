@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" input_vat_ledger.py --date-start 2026-09-01 --debug-run
pause
