@echo off
rem Toggles the local Dexter-1 server. Double-click it, or run: dexter on, off, status or toggle
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0dexter.ps1" %*
set DEXTER_EXIT=%ERRORLEVEL%
if "%~1"=="" pause
exit /b %DEXTER_EXIT%
