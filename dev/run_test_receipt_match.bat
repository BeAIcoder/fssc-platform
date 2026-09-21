@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" dev\test_receipt_match_live.py
