@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" dev\test_invoice_live.py
