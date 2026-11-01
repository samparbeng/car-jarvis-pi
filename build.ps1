# Builds output\car-jarvis.img, a ready-to-flash Raspberry Pi OS image with
# Car Jarvis fully installed, using Docker. From PowerShell in this folder:
#   .\build.ps1                          uses car-jarvis.conf
#   .\build.ps1 -Config other.conf       uses another settings file
# Takes 30-60 minutes (most of it ARM emulation). Downloads are cached in
# work\, so later builds are faster. Run one build at a time.
param([string]$Config = "car-jarvis.conf")
$ErrorActionPreference = "Stop"
$here = $PSScriptRoot
$name = "car-jarvis-build"

$conf = if ([IO.Path]::IsPathRooted($Config)) { $Config } else { Join-Path $here $Config }
if (-not (Test-Path $conf -PathType Leaf)) {
    Write-Host "Settings file not found: $conf" -ForegroundColor Red
    Write-Host "Copy car-jarvis.conf.example to car-jarvis.conf and fill it in first."
    exit 1
}
$conf = (Resolve-Path $conf).Path
# Docker writes progress to stderr; Windows PowerShell would treat that as a fatal error.
$ErrorActionPreference = "Continue"

docker info *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Docker isn't running. Start Docker Desktop and try again." -ForegroundColor Red
    exit 1
}

# Only one build at a time: two builds would fight over the same files.
$running = docker ps -a --filter "name=^$name$" --format "{{.Status}}"
if ($running) {
    Write-Host "A build is already running ($running). Wait for it, or stop it with: docker rm -f $name" -ForegroundColor Red
    exit 1
}

# Lets Docker run the Pi's ARM programs (needed once per Docker Desktop restart; harmless to repeat).
docker run --privileged --rm tonistiigi/binfmt --install arm64 *> $null

$log = Join-Path $here "output\build.log"
New-Item -ItemType Directory -Force (Join-Path $here "output") | Out-Null
Write-Host "Building... (log: $log)"
docker run --rm --privileged --name $name `
    -v "${here}:/build" -v "${conf}:/config/car-jarvis.conf:ro" `
    debian:trixie bash -c "bash /build/builder/build-image.sh 2>&1" | Tee-Object -FilePath $log
exit $LASTEXITCODE
