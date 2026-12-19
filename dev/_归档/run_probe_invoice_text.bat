@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" dev\probe_invoice_text.py
pause
