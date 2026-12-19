@echo off
chcp 65001 >nul
cd /d "%~dp0\.."
".venv\Scripts\python.exe" "dev\owner_rent_raw_fields.py"
echo.
echo RAW_FIELDS_DONE
pause
