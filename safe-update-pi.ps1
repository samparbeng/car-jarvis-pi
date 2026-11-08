# Code-only update with a Pi-side snapshot, health check and automatic rollback.
# Existing settings, models, Python environment and live databases are preserved.
param(
    [switch]$Rollback,
    [string]$Release = "",
    [switch]$CheckOnly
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
    foreach ($part in @('carjarvis','web','VERSION')) { Copy-Item -LiteralPath (Join-Path $appRoot $part) -Destination $stageRoot -Recurse }
    $commit = 'uncommitted'
    if (Get-Command git -ErrorAction SilentlyContinue) {
        $candidate = & git -C $repoRoot rev-parse --short HEAD 2>$null
        if ($candidate -match '^[a-f0-9]+$') { $commit = $candidate }
    }
    @("commit=$commit", "date=$([DateTime]::Now.ToString('yyyy-MM-dd'))", 'modified=yes') | Set-Content -LiteralPath (Join-Path $stageRoot 'BUILD') -Encoding ascii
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
