# Pivot Reversal (Trap Reversal) - install or update on Windows 10 / 11.
#
# Already have the folder (git clone or GitHub ZIP)? Double-click "Setup Windows.bat" in it instead.
# Otherwise open PowerShell (Start menu > type "PowerShell" > Enter) and paste ONE line:
#   irm https://raw.githubusercontent.com/RaviBhardawaj/PivotReversal/main/windows_install/install.ps1 | iex
# If raw.githubusercontent.com is blocked, use the GitHub archive instead (one line):
#   $t="$env:TEMP\pivot_src"; Remove-Item -Recurse -Force $t -EA 0; irm https://codeload.github.com/RaviBhardawaj/PivotReversal/zip/refs/heads/main -OutFile "$t.zip"; Expand-Archive "$t.zip" $t -Force; $env:SRC=(Get-ChildItem $t -Directory)[0].FullName; iex (Get-Content -Raw "$env:SRC\windows_install\install.ps1")
#
# What it does:
#   1. Finds Python 3.12 / 3.11 (installs Python 3.12 with winget when none is found).
#   2. Downloads the app from GitHub into  %USERPROFILE%\Downloads\Pivot Reversal Strategy
#      (set $env:APP first to use another folder). On an update, every replaced file is
#      backed up first, and your own settings (.json files already there), .env,
#      credentials.json and token.pickle are never touched.
#   3. Installs the Python packages (requirements.txt).
#   4. Creates .env from .env.example on the first install and opens it in Notepad.
#   5. Puts a "Trap Reversal" shortcut on the Desktop (starts the glass dashboard).
#   6. Restarts the dashboard if it is already running, so the new code is in use.
# Nothing here places orders.

$ErrorActionPreference = 'Continue'   # pip / python print warnings on stderr; errors are checked one by one
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$ProgressPreference = 'SilentlyContinue'   # Invoke-WebRequest is very slow with the progress bar

$Repo   = 'RaviBhardawaj/PivotReversal'
$Branch = if ($env:BRANCH) { $env:BRANCH } else { 'main' }
$App    = if ($env:APP) { $env:APP } else { Join-Path $env:USERPROFILE 'Downloads\Pivot Reversal Strategy' }

function Say($t)  { Write-Host $t -ForegroundColor Cyan }
function Warn($t) { Write-Host $t -ForegroundColor Yellow }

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
    if ($p -and $p.Source -notlike '*WindowsApps*') { $cands += $p.Source }   # skip the Microsoft Store stub
    foreach ($c in $cands) {
        if ($c -and (Test-Path $c)) {
            $ok = & $c -c "import sys; print(sys.version_info[:2] >= (3, 10))" 2>$null
            if ($ok -eq 'True') { return $c }
        }
    }
    return $null
}

# 1. Python
$Py = Find-Python
if (-not $Py) {
    Say 'Python 3.12 not found. Installing it with winget (a few minutes)...'
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
        $Py = Find-Python
    }
    if (-not $Py) {
        Warn 'Could not install Python automatically.'
        Warn 'Install Python 3.12 from https://www.python.org/downloads/windows/ (tick "Add python.exe to PATH"),'
        Warn 'then paste the install line again.'
        return
    }
}
Say "Python: $Py ($(& $Py --version 2>&1))"

# Run from a downloaded / cloned folder ("Setup Windows.bat"): set up that folder, download nothing.
$Local = $false
if ($PSCommandPath -and -not $env:SRC) {
    $here = Split-Path -Parent (Split-Path -Parent $PSCommandPath)
    if (Test-Path (Join-Path $here 'Options-angel_live-ok.py')) { $App = $here; $Local = $true; $First = $true }
}
if ($Local) { Say "Setting up this folder: $App" } else {
# 2. Download the app (zip of the branch) and check it before changing anything
$Tmp = Join-Path $env:TEMP ("pivot_" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $Tmp | Out-Null
$Zip = Join-Path $Tmp 'app.zip'
if ($env:SRC) {
    # already unpacked (the codeload line in the README, for when raw.githubusercontent.com is blocked)
    Copy-Item -Recurse -Path $env:SRC -Destination (Join-Path $Tmp 'src')
} else {
Say "Downloading $Repo ($Branch)..."
try {
    Invoke-WebRequest -UseBasicParsing -Uri "https://codeload.github.com/$Repo/zip/refs/heads/$Branch" -OutFile $Zip -ErrorAction Stop
} catch {
    try { Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/$Repo/archive/refs/heads/$Branch.zip" -OutFile $Zip -ErrorAction Stop }
    catch { Warn "Download failed: $_. Nothing was changed."; return }
}
Expand-Archive -Path $Zip -DestinationPath $Tmp -Force
}
$Src = Get-ChildItem -Path $Tmp -Directory | Select-Object -First 1
if (-not $Src -or -not (Test-Path (Join-Path $Src.FullName 'Options-angel_live-ok.py'))) {
    Warn 'Download looks incomplete. Nothing was changed.'; return
}
& $Py -m compileall -q (Join-Path $Src.FullName 'Options-angel_live-ok.py') (Join-Path $Src.FullName 'glass_server.py') (Join-Path $Src.FullName 'glass_dashboard.py') | Out-Null
if ($LASTEXITCODE -ne 0) { Warn 'The downloaded code did not compile. Nothing was changed.'; return }

# 3. Copy into the app folder (backup first; skip Mac-only parts and old snapshots)
$First = -not (Test-Path (Join-Path $App 'Options-angel_live-ok.py'))
New-Item -ItemType Directory -Force -Path $App | Out-Null
$Skip = @('PIVOT PROJECT FINAL BACKUP', 'LiveOptionChain.app', 'mac_install', '.vscode', '.github')
$Bk = Join-Path $App ('_backup_' + (Get-Date -Format 'yyyyMMdd_HHmmss') + '_windows')
$n = 0
Get-ChildItem -Path $Src.FullName -Recurse -File -Force | ForEach-Object {
    $rel = $_.FullName.Substring($Src.FullName.Length + 1)
    $top = $rel.Split([char[]]@('\', '/'))[0]
    if ($Skip -contains $top) { return }
    if ($rel -like '*.command' -or $rel -like '*.sh') { return }
    if ($rel -like '*__pycache__*' -or $rel -like '*.pyc') { return }   # Python makes these itself
    $dst = Join-Path $App $rel
    if (Test-Path $dst) {
        if ($rel -like '*.json') { return }     # your own settings stay as they are
        # unchanged: nothing to back up or copy (keeps the update fast and the backup small)
        if ((Get-FileHash -LiteralPath $dst -Algorithm SHA256).Hash -eq (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash) { return }
        $b = Join-Path $Bk $rel
        New-Item -ItemType Directory -Force -Path (Split-Path $b) | Out-Null
        Copy-Item -LiteralPath $dst -Destination $b -Force
    }
    New-Item -ItemType Directory -Force -Path (Split-Path $dst) | Out-Null
    Copy-Item -LiteralPath $_.FullName -Destination $dst -Force
    $n++
}
# Production clean-up (28 Dec): files no longer in the app go to the backup folder
foreach ($old in @('Start Option Chain.bat', 'main.py', 'redo_today_s1.py', 'backfill_missed_entries.py', 'tests\test_backfill_expiries.py', 'ai_analyst.py', 'tests\run_insights_demo.py')) {
    $o = Join-Path $App $old
    if (Test-Path -LiteralPath $o) {
        $b = Join-Path $Bk $old
        New-Item -ItemType Directory -Force -Path (Split-Path $b) | Out-Null
        Move-Item -LiteralPath $o -Destination $b -Force
        Say "Moved $old to the backup folder (no longer used)"
    }
}
Remove-Item -Recurse -Force $Tmp -ErrorAction SilentlyContinue
Say "Installed $n new or changed files into: $App"
if (Test-Path $Bk) { Say "Old files are in: $Bk" }
}

# 4. Python packages
Say 'Installing Python packages (first time: a few minutes)...'
& $Py -m pip install --quiet --upgrade pip 2>$null | Out-Null
& $Py -m pip install --quiet -r (Join-Path $App 'requirements.txt') gspread-formatting tzdata
if ($LASTEXITCODE -ne 0) {
    & $Py -m pip install --quiet --user -r (Join-Path $App 'requirements.txt') gspread-formatting tzdata
    if ($LASTEXITCODE -ne 0) { Warn "Some packages did not install. Run:  `"$Py`" -m pip install -r requirements.txt" }
}

# 5. Desktop shortcut to the dashboard
try {
    $Desk = [Environment]::GetFolderPath('Desktop')
    $W = New-Object -ComObject WScript.Shell
    $L = $W.CreateShortcut((Join-Path $Desk 'Trap Reversal.lnk'))
    $L.TargetPath = Join-Path $App 'Start Glass Dashboard.bat'
    $L.WorkingDirectory = $App
    $L.Save()
    Say 'Desktop shortcut: Trap Reversal'
} catch { Warn "Could not create the Desktop shortcut: $_" }

# 6. .env (keys) - never downloaded, never overwritten
$EnvFile = Join-Path $App '.env'
if (-not (Test-Path $EnvFile)) {
    Copy-Item (Join-Path $App '.env.example') $EnvFile
    Write-Host ''
    Warn 'Created .env. Fill in your Angel One and Dhan keys in the Notepad window, save it,'
    Warn 'or copy .env (and credentials.json, token.pickle) from your Mac into:'
    Warn "  $App"
    Warn 'Then double-click "Trap Reversal" on the Desktop.'
    Start-Process notepad.exe $EnvFile
    return
}
if (-not (Test-Path (Join-Path $App 'credentials.json'))) {
    Warn 'Note: credentials.json (Google Sheet login) is not in the folder; the Sheet log stays off until you copy it from your Mac.'
}

# 7. Restart a running dashboard / launcher so the new code is in use
$running = Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
    Where-Object { $_.CommandLine -like '*glass_server.py*' -or $_.CommandLine -like '*Options-angel_live-ok.py*' }
if ($running) {
    $running | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Say 'Restarted the running app (its window brings it back in about 5 seconds).'
} elseif ($First) {
    Say 'Done. Double-click "Trap Reversal" on the Desktop to start.'
} else {
    Say 'Updated. Starting the dashboard...'
    Start-Process (Join-Path $App 'Start Glass Dashboard.bat') -WorkingDirectory $App
}
