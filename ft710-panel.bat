@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" -m ft710panel %*
if errorlevel 1 pause
