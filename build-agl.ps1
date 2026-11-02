# Builds output\car-jarvis-agl.img: Car Jarvis on Automotive Grade Linux (AGL
# unagi, Flutter IVI demo) for a second SD card. From PowerShell in this folder:
#   .\build-agl.ps1                      both stages
#   .\build-agl.ps1 -Stage base          only the Yocto build of the AGL base image
#   .\build-agl.ps1 -Stage image         only add Car Jarvis to the last base image
#   .\build-agl.ps1 -Config other.conf   another settings file
# Stage "base" builds AGL with Yocto in Docker (Yocto workspace in the Docker
# volume car-jarvis-agl, ~100 GB). The first run takes hours; later runs reuse it.
# Stage "image" takes 15-40 minutes, like build.ps1.
param([string]$Config = "car-jarvis.conf", [ValidateSet("all", "base", "image")][string]$Stage = "all")
$ErrorActionPreference = "Stop"
$here = $PSScriptRoot

$conf = if ([IO.Path]::IsPathRooted($Config)) { $Config } else { Join-Path $here $Config }
if (-not (Test-Path $conf -PathType Leaf)) {
    Write-Host "Settings file not found: $conf" -ForegroundColor Red
    Write-Host "Copy car-jarvis.conf.example to car-jarvis.conf and fill it in first."
    exit 1
}
$conf = (Resolve-Path $conf).Path
$ErrorActionPreference = "Continue"   # Docker writes progress to stderr
docker info *> $null
if ($LASTEXITCODE -ne 0) { Write-Host "Docker isn't running. Start Docker Desktop and try again." -ForegroundColor Red; exit 1 }
foreach ($n in "car-jarvis-agl-base", "car-jarvis-agl-image") {
    if (docker ps -a --filter "name=^$n$" --format "{{.Status}}") {
        Write-Host "A build is already running ($n). Wait for it, or stop it with: docker rm -f $n" -ForegroundColor Red
        exit 1
    }
}
New-Item -ItemType Directory -Force (Join-Path $here "output") | Out-Null

if ($Stage -ne "image") {
    $log = Join-Path $here "output\agl-base-build.log"
    Write-Host "Stage 1: AGL base image (Yocto). Log: $log"
    docker build -q -t car-jarvis-agl-builder (Join-Path $here "agl\builder") | Out-Null
    docker volume create car-jarvis-agl | Out-Null
    docker run --rm -v car-jarvis-agl:/agl car-jarvis-agl-builder chown builder:builder /agl
    docker run --rm --name car-jarvis-agl-base --user builder -v car-jarvis-agl:/agl -v "${here}:/src:ro" `
        car-jarvis-agl-builder bash -c "bash /src/agl/build-base.sh 2>&1" | Tee-Object -FilePath $log
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
if ($Stage -ne "base") {
    $log = Join-Path $here "output\agl-build.log"
    Write-Host "Stage 2: adding Car Jarvis. Log: $log"
    docker run --privileged --rm tonistiigi/binfmt --install arm64 *> $null
    docker run --rm --privileged --name car-jarvis-agl-image `
        -v "${here}:/build" -v "${conf}:/config/car-jarvis.conf:ro" -v car-jarvis-agl:/agl:ro `
        debian:trixie bash -c "bash /build/agl/customize-image.sh 2>&1" | Tee-Object -FilePath $log
}
exit $LASTEXITCODE
