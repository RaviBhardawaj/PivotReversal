@echo off
rem Windows: first-time setup of THIS folder (Python, packages, .env, Desktop shortcut). Downloads nothing.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows_install\install.ps1"
pause
