@echo off
rem Сбросить счётчик найденных: reset_quota.cmd
rem Только одному пользователю: reset_quota.cmd 5808824236
cd /d "%~dp0"
python reset_quota.py %*
echo.