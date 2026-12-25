# Installs or updates Tathkerati on Windows (needs Python 3.10+). ASCII only: "irm | iex" breaks other letters.
#   irm https://abwoowd6-dotcom.github.io/tathkerati/desktop/install.ps1 | iex
# Another folder: set $env:TATHKERATI_DIR first
$ErrorActionPreference = "Stop"
$base = if ($env:TATHKERATI_BASE) { $env:TATHKERATI_BASE } else { "https://abwoowd6-dotcom.github.io/tathkerati/desktop" }
$dir = if ($env:TATHKERATI_DIR) { $env:TATHKERATI_DIR } else { "$HOME\Reminders" }
$py = $null
foreach ($c in @("python", "py")) {
  $exe = & { $ErrorActionPreference = "SilentlyContinue"; & $c -c "import sys, tkinter; print(sys.executable if sys.version_info >= (3, 10) else '')" 2>$null }
  if ($exe) { $py = "$exe".Trim(); break }
}
if (-not $py) { Write-Host "Python 3.10+ is needed: https://www.python.org/downloads/ (tick 'Add python.exe to PATH')"; return }
New-Item -ItemType Directory -Force $dir | Out-Null
$files = "reminders.pyw", "cloud.py", "team.py", "board.py", "cards.py", "window.py", "claude_link.py", "icon.ico"
$new = Join-Path $dir "update-new"
New-Item -ItemType Directory -Force $new | Out-Null
foreach ($f in $files) { Invoke-WebRequest -UseBasicParsing "$base/$($f)?v=$([DateTimeOffset]::Now.ToUnixTimeSeconds())" -OutFile (Join-Path $new $f) }
$ErrorActionPreference = "Continue"
& $py -m pip install -q --disable-pip-version-check "customtkinter>=5.2.2" "pywebview==6.2.1" "pillow>=10" pystray certifi
if ($LASTEXITCODE) { Write-Host "pip failed, nothing was changed"; return }
$ErrorActionPreference = "Stop"
# Stop only the copy that runs from this folder, then swap the files
Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object { $_.CommandLine -like "*$dir\reminders.pyw*" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Start-Sleep 3
if (Test-Path "$dir\reminders.pyw") {
  $old = Join-Path $dir ("backup-" + (Get-Date -Format "yyyyMMdd-HHmmss")); New-Item -ItemType Directory $old | Out-Null
  foreach ($f in $files) { if (Test-Path "$dir\$f") { Copy-Item "$dir\$f" $old } }
}
foreach ($f in $files) { Move-Item -Force (Join-Path $new $f) (Join-Path $dir $f) }
Remove-Item $new
if (-not $env:TATHKERATI_NO_START) { Start-Process (Join-Path (Split-Path $py) "pythonw.exe") -ArgumentList "`"$dir\reminders.pyw`"" -WorkingDirectory $dir }
Write-Host "Tathkerati is ready in $dir"
