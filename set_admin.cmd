@echo off
rem Выдать права админа: set_admin.cmd 123456789
rem Забрать права:        set_admin.cmd 123456789 off
cd /d "%~dp0"
python set_admin.py %*
echo.