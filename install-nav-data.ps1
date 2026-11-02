# Copies the offline map, roads and places (work\nav-data, built by nav/build-nav-data.sh) to the Pi.
# Run update-pi.ps1 first. About 3 GB: takes a while over Wi-Fi, and asks for the Pi password once at the end.
$ErrorActionPreference = "Continue"
$here = $PSScriptRoot
$data = Join-Path $here "work\nav-data"
if (-not (Test-Path (Join-Path $data "SHA256SUMS"))) { Write-Host "No map data in $data yet." -ForegroundColor Red; exit 1 }

$conf = @{}
Get-Content (Join-Path $here "car-jarvis.conf") | ForEach-Object {
    if ($_ -match '^\s*([A-Z0-9_]+)\s*=(.*)$') { $conf[$Matches[1]] = $Matches[2].Trim().Trim('"') }
}
$user = if ($conf.PI_USER) { $conf.PI_USER } else { "jarvis-admin" }
$pihost = if ($conf.PI_HOSTNAME) { "$($conf.PI_HOSTNAME).local" } else { "car-jarvis.local" }
$target = "$user@$pihost"

Write-Host "Copying map data to $target ..."
ssh -n $target "mkdir -p ~/nav-data"
scp -r "$data\*" "${target}:nav-data/"
if ($LASTEXITCODE -ne 0) { Write-Host "The copy failed." -ForegroundColor Red; exit 1 }

Write-Host "Installing it (type the Pi password at [sudo] password; nothing shows while you type)..." -ForegroundColor Cyan
ssh -t $target 'cd ~/nav-data && sha256sum -c SHA256SUMS && sudo install -d -o jarvis -g jarvis /var/lib/car-jarvis/nav && sudo mkdir -p /var/lib/car-jarvis/nav/assets && sudo tar xf assets.tar -C /var/lib/car-jarvis/nav/assets && sudo mv -f valhalla_tiles.tar places.db map.pmtiles manifest.txt /var/lib/car-jarvis/nav/ && sudo chown -R jarvis:jarvis /var/lib/car-jarvis/nav && sudo systemctl restart jarvis-nav && cd ~ && rm -rf ~/nav-data'
if ($LASTEXITCODE -eq 0) {
    Write-Host "Done. Open http://$pihost/dash - you can close this window." -ForegroundColor Green
} else {
    Write-Host "It did not install (exit $LASTEXITCODE). Tell Claude what the window says above." -ForegroundColor Red
}
