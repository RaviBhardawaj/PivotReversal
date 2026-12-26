@echo off
rem Windows: turns auto mode off (stops it and no longer starts it at login).
schtasks /End /TN "PivotReversal Auto Mode" >nul 2>&1
schtasks /Delete /F /TN "PivotReversal Auto Mode" >nul 2>&1
echo Auto mode is OFF.
pause
