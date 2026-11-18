<#
.SYNOPSIS
  Install (or remove) Claude Buddy for the current Windows user: a tray icon that
  reminds you when a Claude Desktop chat is waiting on you.

.EXAMPLE
  .\Install-ClaudeBuddy.ps1              # install, add to Startup, start it
  .\Install-ClaudeBuddy.ps1 -Sync        # same, plus one list with your other computers (Mac)
                                         # through your OneDrive: see README, "Mac"
  .\Install-ClaudeBuddy.ps1 -GitHub      # same, and it updates itself from GitHub releases:
                                         # run it from a git clone of the repo (with -Sync too)
  .\Install-ClaudeBuddy.ps1 -Uninstall   # stop it, remove the Startup shortcut and files

  No admin rights needed. Needs Python 3.10+ with PyQt5 (py -m pip install PyQt5).
  Not needed with a Time Tracker that has Claude Buddy built in (claude_buddy_enabled):
  this copy then quits on its own and the tracker reminds instead.
#>
param([switch]$Uninstall, [switch]$Sync, [switch]$GitHub)

$ErrorActionPreference = 'Stop'
$dst = Join-Path $env:LOCALAPPDATA 'TimeTracker\claude_buddy'
$lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'Claude Buddy.lnk'

function Stop-Buddy {
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" |
        Where-Object { $_.CommandLine -match 'claude_buddy_tray\.py' } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
}

if ($Uninstall) {
    Stop-Buddy
    if (Test-Path $lnk) { Remove-Item $lnk }
    if (Test-Path $dst) { Remove-Item $dst -Recurse }
    Write-Host 'Claude Buddy removed.'
    return
}

$pyw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $pyw) { throw 'pythonw.exe not found on PATH. Install Python 3 from python.org first.' }
$py = Join-Path (Split-Path $pyw) 'python.exe'
# No stderr: Windows PowerShell 5.1 turns a native command's stderr into an error under 'Stop'
& $py -c "import importlib.util as u, sys; sys.exit(0 if u.find_spec('PyQt5') else 1)"
if ($LASTEXITCODE -ne 0) { throw "PyQt5 missing. Run: `"$py`" -m pip install PyQt5" }

if ($GitHub) {
    if (-not (Test-Path (Join-Path $PSScriptRoot '.git'))) {
        throw "-GitHub needs this script to run from a git clone of the repo: git clone https://github.com/Brandon84-alt/claude-buddy.git"
    }
    $env:GCM_INTERACTIVE = 'never'
    & git -C $PSScriptRoot fetch --quiet --tags origin
    if ($LASTEXITCODE -ne 0) { throw 'This PC cannot reach the repo on GitHub with git: sign in to GitHub with git once, then run this again.' }
}

# The three .py files: next to this script, or in src\ (the GitHub repo's layout)
$here = if (Test-Path (Join-Path $PSScriptRoot 'src\claude_buddy.py')) { Join-Path $PSScriptRoot 'src' } else { $PSScriptRoot }
New-Item -ItemType Directory -Force $dst | Out-Null
Copy-Item (Join-Path $here 'claude_buddy.py'), (Join-Path $here 'claude_buddy_qt.py'),
          (Join-Path $here 'claude_buddy_tray.py') $dst -Force
$script = Join-Path $dst 'claude_buddy_tray.py'

if ($Sync) {
    if (-not $env:OneDriveCommercial) { throw 'Work OneDrive not found: sign in to OneDrive, then run this again.' }
    New-Item -ItemType Directory -Force (Join-Path $env:OneDriveCommercial 'Claude Buddy') | Out-Null
    $settings = Join-Path $env:LOCALAPPDATA 'TimeTracker\data\claude_buddy.json'
    # Written as %OneDriveCommercial%\Claude Buddy (expanded when read): no accented path in the file
    & $py -c "import json,os,sys; p=sys.argv[1]; s=json.load(open(p,encoding='utf-8-sig')) if os.path.exists(p) else {}; s['sync_dir']=r'%OneDriveCommercial%\Claude Buddy'; os.makedirs(os.path.dirname(p),exist_ok=True); json.dump(s,open(p,'w',encoding='utf-8'),indent=2)" $settings
    Write-Host "One list with your other computers, through: $env:OneDriveCommercial\Claude Buddy"
}

if ($GitHub) {
    $settings = Join-Path $env:LOCALAPPDATA 'TimeTracker\data\claude_buddy.json'
    # The clone's path goes through the environment: an accented path survives it, unlike an argument
    $env:CB_UPDATE_REPO = $PSScriptRoot
    & $py -c "import json,os,sys; p=sys.argv[1]; s=json.load(open(p,encoding='utf-8-sig')) if os.path.exists(p) else {}; s['update_repo']=os.environ['CB_UPDATE_REPO']; os.makedirs(os.path.dirname(p),exist_ok=True); json.dump(s,open(p,'w',encoding='utf-8'),indent=2,ensure_ascii=False)" $settings
    Write-Host "Updates itself from GitHub releases, through the clone at: $PSScriptRoot"
}

$s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
$s.TargetPath = $pyw
$s.Arguments = '"' + $script + '"'
$s.WorkingDirectory = $dst
$s.Description = 'Claude Buddy: reminds you when a Claude chat is waiting on you'
$s.Save()

Stop-Buddy
Start-Process -FilePath $pyw -ArgumentList ('"' + $script + '"') -WorkingDirectory $dst
& $py $script --check
Write-Host "`nClaude Buddy installed and started (tray icon). Starts at every login."
