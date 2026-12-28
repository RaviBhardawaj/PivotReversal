# Windows launcher used by the .bat files next to the app (keeps the PC awake, restarts after a crash).
#   glass    -> glass_server.py   (dashboard on http://127.0.0.1:8780)
#   crude    -> Crude Oil (MCX) engine only, http://127.0.0.1:8781 (glass also starts it next to NIFTY)
#   scanner  -> Options-angel_live-ok.py (Tk launcher window)
#   dhan     -> dhan_api_check.py (read-only Dhan check)
#   test     -> test_connections.py (logins only)
#   diag     -> diagnose_strikes.py (why strikes do not map; read-only)
param([string]$What = 'glass')

$App = Split-Path -Parent $PSScriptRoot
Set-Location $App
$env:PYTHONUTF8 = '1'                 # files and console in UTF-8 (the app prints and writes Rs / emoji)
$env:PYTHONIOENCODING = 'utf-8'
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}

function Find-Python {
    $cands = @()
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py) {
        foreach ($v in '-3.12', '-3.11') {
            try { $exe = (& $py.Source $v -c "import sys; print(sys.executable)" 2>$null); if ($LASTEXITCODE -eq 0 -and $exe) { $cands += $exe.Trim() } } catch {}
        }
    }
    foreach ($v in '312', '311') {
        $cands += Join-Path $env:LOCALAPPDATA "Programs\Python\Python$v\python.exe"
        $cands += Join-Path $env:ProgramFiles "Python$v\python.exe"
    }
    $p = Get-Command python -ErrorAction SilentlyContinue
    if ($p -and $p.Source -notlike '*WindowsApps*') { $cands += $p.Source }
    foreach ($c in $cands) { if ($c -and (Test-Path $c)) { return $c } }
    return $null
}

# Auto mode already runs the app on this PC: open its dashboard instead of starting a second copy
# (a second copy would log in to Dhan again and double the feed, sheet and orders).
if ($What -eq 'glass' -or $What -eq 'scanner') {
    $port = if ($env:GLASS_DASHBOARD_PORT) { $env:GLASS_DASHBOARD_PORT } else { 8780 }
    try {
        $h = Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 "http://127.0.0.1:$port/api/health"
        if ($h.Content -match '"ok"') {
            Write-Host "The app is already running (auto mode). Opening http://127.0.0.1:$port/"
            Start-Process "http://127.0.0.1:$port/"; Start-Sleep 5; exit 0
        }
    } catch {}
}

$Py = Find-Python
if (-not $Py) {
    & (Join-Path $PSScriptRoot 'install.ps1')
    $Py = Find-Python
}
if (-not $Py) {
    Write-Host 'Python 3 not found. Run the Windows install line again (see README), or install Python 3.12 from python.org.' -ForegroundColor Yellow
    Read-Host 'Press Enter to close'; exit 1
}
# First run from a fresh folder: packages missing or no .env -> run the setup once.
& $Py -c "import SmartApi, dotenv, pandas, websocket" 2>$null
if ($LASTEXITCODE -ne 0 -or -not (Test-Path (Join-Path $App '.env'))) {
    Write-Host 'First run on this PC: running setup (Python packages, .env, Desktop shortcut)...' -ForegroundColor Cyan
    & (Join-Path $PSScriptRoot 'install.ps1')
}
if (-not (Test-Path (Join-Path $App '.env'))) {
    Write-Host ".env not found in $App (Angel One / Dhan keys are needed). Copy it from your Mac or fill in .env.example and save it as .env." -ForegroundColor Yellow
    Read-Host 'Press Enter to close'; exit 1
}

if ($What -eq 'crude') {
    # Crude Oil runs as a second dashboard next to NIFTY: own port, own trades/orders/levels and sheet tabs
    $env:PIVOT_SYMBOL = 'CRUDEOIL'
    $env:PIVOT_EXCHANGE = 'MCX'
    $env:PIVOT_DATA_DIR = 'instances\CRUDEOIL'
    $env:PIVOT_SHEET_SUFFIX = 'CRUDE'
    if (-not $env:GLASS_DASHBOARD_PORT) { $env:GLASS_DASHBOARD_PORT = '8781' }
}
switch ($What) {
    'scanner' { $Script = 'Options-angel_live-ok.py'; $Title = 'Trap Reversal - Option Chain' }
    'dhan'    { $Script = 'dhan_api_check.py';        $Title = 'Dhan API check' }
    'test'    { $Script = 'test_connections.py';      $Title = 'Test connections' }
    'diag'    { $Script = 'diagnose_strikes.py';      $Title = 'Strike mapping check' }
    'crude'   { $Script = 'glass_server.py';          $Title = 'Trap Reversal - Crude Oil (MCX)' }
    default   { $Script = 'glass_server.py';          $Title = 'Trap Reversal - Glass Dashboard' }
}
$Host.UI.RawUI.WindowTitle = $Title
# START by itself (28 Dec): every enabled symbol's scanner at 09:00 IST, or at once later in a session.
# Only START: TEST / LIVE and AUTO-TRADE are not changed. GLASS_AUTOSTART=0 turns it off.
if (($What -eq 'glass' -or $What -eq 'crude') -and -not $env:GLASS_AUTOSTART) { $env:GLASS_AUTOSTART = '1' }
Write-Host "  Python : $Py ($(& $Py --version 2>&1))"
Write-Host "  Folder : $App"
if ($What -eq 'dhan' -or $What -eq 'test' -or $What -eq 'diag') {
    & $Py $Script
    Read-Host 'Press Enter to close'; exit
}
if ($What -eq 'glass' -or $What -eq 'crude') { Write-Host "  URL    : http://127.0.0.1:$(if ($env:GLASS_DASHBOARD_PORT) { $env:GLASS_DASHBOARD_PORT } else { 8780 })/" }
Write-Host ''

# Keep Windows awake (no sleep, screen on) while this window is open, like caffeinate on the Mac.
try {
    Add-Type -Namespace PivotWin -Name Power -MemberDefinition '[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint esFlags);'
    [PivotWin.Power]::SetThreadExecutionState([uint32]2147483651) | Out-Null
} catch {}

# A crash or freeze (exit code not 0) restarts it after 5 s; close the window or Ctrl+C to stop.
while ($true) {
    & $Py $Script
    $code = $LASTEXITCODE
    if ($code -eq 0 -or $code -eq 130 -or $code -eq -1073741510) { break }   # normal exit / Ctrl+C
    Write-Host "  App exited with code $code at $(Get-Date -Format HH:mm:ss), restarting in 5 s (Ctrl+C to stop)" -ForegroundColor Yellow
    $env:GLASS_NO_BROWSER = '1'
    $env:LOC_AUTOSTART = '1'
    Start-Sleep -Seconds 5
}
Read-Host 'Stopped. Press Enter to close this window'
