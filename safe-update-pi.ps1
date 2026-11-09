# Code-only update with a Pi-side snapshot, health check and automatic rollback.
# Existing settings, models, Python environment and live databases are preserved.
# Installs the current commit (HEAD), exactly as committed: files that aren't committed, and
# Windows line endings from this checkout, never reach the Pi. -WorkingCopy installs this folder's
# files as they are instead (Settings then says "with changes not yet committed").
param(
    [switch]$Rollback,
    [string]$Release = "",
    [switch]$CheckOnly,
    [switch]$WorkingCopy
)
$ErrorActionPreference = "Stop"
$repoRoot = $PSScriptRoot
$settings = @{}
Get-Content -LiteralPath (Join-Path $repoRoot 'car-jarvis.conf') | ForEach-Object {
    if ($_ -match '^\s*(PI_USER|PI_HOSTNAME)\s*=(.*)$') { $settings[$Matches[1]] = $Matches[2].Trim().Trim('"') }
}
$piUser = if ($settings.PI_USER) { $settings.PI_USER } else { 'jarvis-admin' }
$piName = if ($settings.PI_HOSTNAME) { "$($settings.PI_HOSTNAME).local" } else { 'car-jarvis.local' }
if ($piUser -notmatch '^[a-z_][a-z0-9_-]*$' -or $piName -notmatch '^[a-zA-Z0-9.-]+$') { throw 'Invalid SSH user or hostname' }
if ($Release -and $Release -notmatch '^[a-zA-Z0-9TzZ-]+$') { throw 'Invalid release name' }
$target = "$piUser@$piName"
if ($Rollback) {
    $restoreCommand = 'sudo /usr/local/sbin/jarvis-release rollback'
    if ($Release) { $restoreCommand += " --release $Release" }
    & ssh -t $target $restoreCommand
    if ($LASTEXITCODE -ne 0) { throw 'Rollback failed; previous snapshots remain on the Pi.' }
    exit 0
}
$tag = [guid]::NewGuid().ToString('N')
$stageRoot = Join-Path (Join-Path $repoRoot 'work') "safe-update-$tag"
$remoteStage = "/home/$piUser/car-jarvis-update-$tag"
$intendedParent = [IO.Path]::GetFullPath((Join-Path $repoRoot 'work')) + [IO.Path]::DirectorySeparatorChar
try {
    New-Item -ItemType Directory -Force -Path $stageRoot | Out-Null
    $appRoot = Join-Path $repoRoot 'overlay/opt/car-jarvis'
    $appPaths = @('overlay/opt/car-jarvis/carjarvis', 'overlay/opt/car-jarvis/web', 'overlay/opt/car-jarvis/VERSION')
    $commit = & git -C $repoRoot rev-parse --short HEAD
    if ($LASTEXITCODE -ne 0 -or $commit -notmatch '^[a-f0-9]+$') { throw 'This folder is not a git checkout; use -WorkingCopy' }
    $dirty = & git -C $repoRoot status --porcelain --untracked-files=all -- @appPaths
    if ($WorkingCopy) {
        foreach ($part in @('carjarvis','web','VERSION')) { Copy-Item -LiteralPath (Join-Path $appRoot $part) -Destination $stageRoot -Recurse }
        $modified = if ($dirty) { 'yes' } else { 'no' }
    } else {
        if ($dirty) {
            Write-Host "Not included (not committed):" -ForegroundColor Yellow
            $dirty | ForEach-Object { Write-Host "  $_" -ForegroundColor Yellow }
            Write-Host "Installing commit $commit. Commit them first, or use -WorkingCopy." -ForegroundColor Yellow
        }
        $archive = Join-Path $stageRoot 'release.tar'
        & git -C $repoRoot -c core.autocrlf=false archive --format=tar -o $archive HEAD @appPaths
        if ($LASTEXITCODE -ne 0) { throw 'Could not export the commit' }
        & tar -xf $archive -C $stageRoot
        if ($LASTEXITCODE -ne 0) { throw 'Could not unpack the commit' }
        Remove-Item -LiteralPath $archive
        foreach ($part in @('carjarvis','web','VERSION')) { Move-Item -LiteralPath (Join-Path $stageRoot "overlay/opt/car-jarvis/$part") -Destination $stageRoot }
        Remove-Item -LiteralPath (Join-Path $stageRoot 'overlay') -Recurse -Force
        $modified = 'no'
    }
    $date = & git -C $repoRoot log -1 --format=%cs HEAD
    @("commit=$commit", "date=$date", "modified=$modified") | Set-Content -LiteralPath (Join-Path $stageRoot 'BUILD') -Encoding ascii
    & ssh $target "mkdir -p $remoteStage"
    if ($LASTEXITCODE -ne 0) { throw 'Could not create remote staging directory' }
    foreach ($part in @('carjarvis','web','VERSION','BUILD')) {
        & scp -q -r (Join-Path $stageRoot $part) "${target}:$remoteStage/"
        if ($LASTEXITCODE -ne 0) { throw "Could not upload $part" }
    }
    $action = if ($CheckOnly) { 'check' } else { 'install' }
    & ssh -t $target "sudo /usr/local/sbin/jarvis-release $action --source $remoteStage"
    if ($LASTEXITCODE -ne 0) { throw 'Update failed. The Pi updater reports whether previous code was restored.' }
    Write-Host 'Finished. Current settings and microphone selection were preserved.'
    # This directory was generated above from a GUID and a validated username.
    & ssh $target "rm -rf -- $remoteStage"
} finally {
    $resolvedStage = [IO.Path]::GetFullPath($stageRoot)
    if ($resolvedStage.StartsWith($intendedParent, [StringComparison]::OrdinalIgnoreCase) -and (Split-Path $resolvedStage -Leaf) -eq "safe-update-$tag") {
        if (Test-Path -LiteralPath $resolvedStage) { Remove-Item -LiteralPath $resolvedStage -Recurse -Force }
    }
}
