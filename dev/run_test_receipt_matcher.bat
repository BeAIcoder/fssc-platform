@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" -m pytest tests/test_receipt_matcher.py -q --no-header %*
