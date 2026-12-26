@echo off
rem Windows: double-click once. The app then runs by itself every trading day (NIFTY + CRUDE OIL):
rem starts 08:45 IST, presses START at 09:00 (WebSocket + strike mapping), stops at 23:30, and sends everything
rem to the web dashboard. It starts by itself when you log in. Turn it off with "Auto Mode Off.bat".
cd /d "%~dp0"
set "PYW="
for /f "delims=" %%p in ('where pythonw 2^>nul') do if not defined PYW set "PYW=%%p"
if not defined PYW for /f "delims=" %%p in ('py -3 -c "import sys,os;print(os.path.join(os.path.dirname(sys.executable),'pythonw.exe'))" 2^>nul') do set "PYW=%%p"
if not defined PYW ( echo Python not found. Run "Setup Windows.bat" first. & pause & exit /b 1 )
schtasks /Create /F /TN "PivotReversal Auto Mode" /SC ONLOGON /RL LIMITED /TR "\"%PYW%\" \"%~dp0auto_runner.py\"" >nul
if errorlevel 1 ( echo Could not create the task. & pause & exit /b 1 )
rem never sleep while plugged in, so the market feed keeps running
powercfg /change standby-timeout-ac 0 >nul 2>&1
schtasks /Run /TN "PivotReversal Auto Mode" >nul
echo Auto mode is ON. The app runs by itself every trading day, 09:00 to 23:30 and starts when you log in.
echo Keep the PC plugged in, logged in and online. Logs: %~dp0logs\^<date^>\engine.log
pause
