@echo off
rem Windows: read-only check of every Dhan data call the app needs (no orders).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows_install\run.ps1" dhan
