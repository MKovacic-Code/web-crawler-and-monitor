@echo off
setlocal
set "SCRIPT_DIR=%~dp0"
pushd "%SCRIPT_DIR%" >nul
set "PYTHON_BIN=pythonw.exe"
where pythonw.exe >nul 2>&1
if errorlevel 1 set "PYTHON_BIN=python.exe"
start "" "%PYTHON_BIN%" "%SCRIPT_DIR%web_crawler_enhanced.py" --gui
popd >nul
