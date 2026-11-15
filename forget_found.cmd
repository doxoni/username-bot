@echo off
rem Забыть все выданные имена: forget_found.cmd
rem Бот снова сможет предлагать те же имена. Квоты не трогаются.
cd /d "%~dp0"
python forget_found.py
echo.