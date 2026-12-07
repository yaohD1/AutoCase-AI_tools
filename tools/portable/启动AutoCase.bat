@echo off
rem AutoCase portable launcher. Keep this file ASCII-only: cmd parses batch files
rem with the console code page, and Chinese text here shows up as mojibake.
setlocal
cd /d "%~dp0"
title AutoCase
set PYTHONIOENCODING=utf-8
".\runtime\python\python.exe" ".\launcher.py"
if errorlevel 1 pause
