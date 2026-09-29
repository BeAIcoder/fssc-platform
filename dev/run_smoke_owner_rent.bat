@echo off
cd /d "%~dp0..\dist"
for /d %%D in (*) do if exist "%%D\*.exe" for %%B in ("%%D\*.bat") do start "" "%%B"
powershell -NoProfile -Command "Start-Sleep -Seconds 30; Get-Process | Where-Object { $_.ProcessName -like '*鍙拌处*' -or $_.ProcessName -like '*绉熼噾*' } | Select-Object Id, ProcessName, MainWindowTitle | Format-Table -AutoSize"
echo SMOKE_CHECK_DONE
powershell -NoProfile -Command "Get-Process | Where-Object { $_.ProcessName -like '*鍙拌处*' -or $_.ProcessName -like '*绉熼噾*' } | Stop-Process -Force"
echo SMOKE_KILLED
