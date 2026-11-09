# Copies the latest Car Jarvis code to a running Pi and restarts the services.
# Run from PowerShell:   & "C:\LocGit\android app\car-jarvis-pi\update-pi.ps1"
#
# The first time, it also makes an SSH key on this PC (if there isn't one) and
# puts it on the Pi, so it asks for the Pi password once; after that, updates
# (and ssh car-jarvis.local) work without a password.
param([switch]$FullInstall, [switch]$Rollback, [switch]$CheckOnly, [string]$Release = "", [switch]$WorkingCopy)
if (-not $FullInstall) {
    & (Join-Path $PSScriptRoot 'safe-update-pi.ps1') -Rollback:$Rollback -CheckOnly:$CheckOnly -Release $Release -WorkingCopy:$WorkingCopy
    exit $LASTEXITCODE
}
if ($Rollback -or $CheckOnly) { throw 'Use -Rollback / -CheckOnly without -FullInstall.' }

$ErrorActionPreference = "Continue"
$here = $PSScriptRoot

# User and hostname from car-jarvis.conf.
$conf = @{}
Get-Content (Join-Path $here "car-jarvis.conf") | ForEach-Object {
    if ($_ -match '^\s*([A-Z0-9_]+)\s*=(.*)$') { $conf[$Matches[1]] = $Matches[2].Trim().Trim('"') }
}
$user = if ($conf.PI_USER) { $conf.PI_USER } else { "jarvis-admin" }
$pihost = if ($conf.PI_HOSTNAME) { "$($conf.PI_HOSTNAME).local" } else { "car-jarvis.local" }
$target = "$user@$pihost"

# Which commit this is, for the Version card in Settings (overlay/opt/car-jarvis/BUILD, not in git).
function Write-BuildInfo($root, $dest) {
    $commit = git -C $root rev-parse --short HEAD 2>$null
    if (-not $commit) { return }
    $date = git -C $root log -1 --format=%cs
    $changed = git -C $root status --porcelain -- overlay setup.sh requirements.txt | Where-Object { $_ -notmatch "car-jarvis/BUILD$" }
    $modified = if ($changed -and $WorkingCopy) { "yes" } else { "no" }
    Set-Content -Path $dest -Value "commit=$commit", "date=$date", "modified=$modified" -Encoding ascii
}

# 1. An SSH key for this PC, and the Pi trusting it.
$key = Join-Path $env:USERPROFILE ".ssh\id_ed25519"
if (-not (Test-Path $key)) {
    Write-Host "Making an SSH key for this PC..."
    New-Item -ItemType Directory -Force (Split-Path $key) | Out-Null
    ssh-keygen -q -t ed25519 -N '""' -f $key
}
ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new $target true 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Adding this PC's key to the Pi. Type the Pi password ($user) when asked:" -ForegroundColor Cyan
    Get-Content "$key.pub" | ssh -o StrictHostKeyChecking=accept-new $target "mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 700 ~/.ssh && chmod 600 ~/.ssh/authorized_keys"
    if ($LASTEXITCODE -ne 0) { Write-Host "Couldn't log in to $target." -ForegroundColor Red; exit 1 }
}

# 2. Copy the project (without the big build folders) and install the code.
Write-Host "Copying Car Jarvis to $target ..."
$stage = Join-Path $env:TEMP "car-jarvis-update"
Remove-Item -Recurse -Force $stage -ErrorAction SilentlyContinue
New-Item -ItemType Directory $stage | Out-Null
# From the commit, with Unix line endings (a CRLF setup.sh fails on the Pi), unless -WorkingCopy.
$items = "overlay", "setup.sh", "requirements.txt", "car-jarvis.conf.example", "README.md"
if ($WorkingCopy) {
    foreach ($item in $items) { Copy-Item -Recurse (Join-Path $here $item) $stage }
} else {
    $dirty = git -C $here status --porcelain --untracked-files=all -- @items
    if ($dirty) { Write-Host "Not committed, so not included (use -WorkingCopy to include):" -ForegroundColor Yellow; $dirty | ForEach-Object { Write-Host "  $_" } }
    git -C $here -c core.autocrlf=false archive --format=tar -o (Join-Path $stage "release.tar") HEAD @items
    tar -xf (Join-Path $stage "release.tar") -C $stage
    Remove-Item (Join-Path $stage "release.tar")
}
ssh -n $target "mkdir -p ~/car-jarvis-pi"
Write-BuildInfo $here (Join-Path $stage "overlay\opt\car-jarvis\BUILD")
scp -q -r "$stage\*" "${target}:car-jarvis-pi/"
Write-Host "Running setup.sh on the Pi: installs new packages and services, keeps your settings there (asks for the Pi password for sudo)..."
ssh -t $target "cd ~/car-jarvis-pi && sudo bash setup.sh --no-test && echo 'Car Jarvis updated.'"
Remove-Item -Recurse -Force $stage -ErrorAction SilentlyContinue
