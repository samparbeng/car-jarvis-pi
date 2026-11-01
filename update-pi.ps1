# Copies the latest Car Jarvis code to a running Pi and restarts the services.
# Run from PowerShell:   & "C:\LocGit\android app\car-jarvis-pi\update-pi.ps1"
#
# The first time, it also makes an SSH key on this PC (if there isn't one) and
# puts it on the Pi, so it asks for the Pi password once; after that, updates
# (and ssh car-jarvis.local) work without a password.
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
foreach ($item in "overlay", "setup.sh", "requirements.txt", "car-jarvis.conf.example", "README.md") {
    Copy-Item -Recurse (Join-Path $here $item) $stage
}
ssh $target "mkdir -p ~/car-jarvis-pi"
scp -q -r "$stage\*" "${target}:car-jarvis-pi/"
Write-Host "Installing and restarting services (it may ask for the Pi password for sudo)..."
ssh -t $target "sudo cp -r ~/car-jarvis-pi/overlay/opt/car-jarvis/carjarvis ~/car-jarvis-pi/overlay/opt/car-jarvis/web /opt/car-jarvis/ && sudo chmod -R a+rX /opt/car-jarvis/carjarvis /opt/car-jarvis/web && sudo systemctl restart jarvis-brain jarvis-web jarvis-tts jarvis-stt jarvis-listen jarvis-output jarvis-player && echo 'Car Jarvis updated.'"
Remove-Item -Recurse -Force $stage -ErrorAction SilentlyContinue
