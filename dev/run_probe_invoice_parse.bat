@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" dev\probe_invoice_parse.py
pause
