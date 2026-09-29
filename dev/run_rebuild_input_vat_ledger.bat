@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" dev\rebuild_input_vat_ledger.py %*
pause
