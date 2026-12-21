@echo off
rem Windows: double-click to start the glass dashboard (http://127.0.0.1:8780). Use it instead of Start Option Chain, not at the same time.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows_install\run.ps1" glass
