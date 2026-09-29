@echo off
cd /d "%~dp0.."
".venv\Scripts\python.exe" scripts\build_owner_rent_tool.py
echo.
echo BUILD_DONE
