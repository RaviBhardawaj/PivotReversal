@echo off
rem Windows: read-only check of why strikes do not map (clock, logins, instrument list, candles). Writes diagnose_report.txt.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows_install\run.ps1" diag
