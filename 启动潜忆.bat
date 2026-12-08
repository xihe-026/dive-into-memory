@echo off
cd /d "%~dp0"
title Dive into Memory

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0_start.ps1"
if errorlevel 1 pause
exit /b 0
