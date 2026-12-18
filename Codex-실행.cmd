@echo off
cd /d "%~dp0"
if exist "%~dp0runtime\pythonw.exe" (
    start "" "%~dp0runtime\pythonw.exe" "%~dp0dashboard.pyw" %*
) else (
    start "" pythonw.exe "%~dp0dashboard.pyw" %*
)
