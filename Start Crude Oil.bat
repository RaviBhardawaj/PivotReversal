@echo off
rem Windows: double-click to start the Crude Oil (MCX) dashboard on http://127.0.0.1:8781. It runs next to the NIFTY dashboard with its own trades, orders and sheet tabs.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows_install\run.ps1" crude
