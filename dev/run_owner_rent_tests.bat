@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" -m pytest tests/test_owner_rent_ledger.py -q --no-header
