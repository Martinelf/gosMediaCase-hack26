@echo off
cd /d "%~dp0"
start "GigaAM" powershell.exe -NoExit -NoProfile -ExecutionPolicy Bypass -File ".\run-asr.ps1"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\run.ps1"
if errorlevel 1 pause
