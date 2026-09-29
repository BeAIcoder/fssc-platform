@echo off
chcp 65001 >nul
cd /d "%~dp0.."
".venv\Scripts\python.exe" "dev\owner_rent_approval_probe.py"
echo.
echo APPROVAL_PROBE_DONE
pause
