@echo off
rem Windows: broker logins only (no orders).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows_install\run.ps1" test
