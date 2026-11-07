# Another way to sign the Pi in to your YouTube account (the usual way: Settings on the dashboard,
# YouTube account), by copying a cookies.txt file from your browser:
#   1. In Chrome, sign in to youtube.com, then use an extension such as "Get cookies.txt LOCALLY"
#      to export the cookies for youtube.com (Netscape format).
#   2. .\install-youtube-cookies.ps1 C:\path\to\youtube.com_cookies.txt
# The file signs in as you: keep it private, and delete your copy afterwards. Signing out of
# YouTube in that browser ends the Pi's sign-in too; run this again then.
param([Parameter(Mandatory = $true)][string]$Cookies)
$ErrorActionPreference = "Continue"
$here = $PSScriptRoot
if (-not (Test-Path $Cookies)) { Write-Host "No file at $Cookies" -ForegroundColor Red; exit 1 }
if (-not (Select-String -Path $Cookies -Pattern "youtube\.com" -Quiet)) {
    Write-Host "That file has no youtube.com cookies. Export them while signed in to youtube.com." -ForegroundColor Red; exit 1
}

$conf = @{}
Get-Content (Join-Path $here "car-jarvis.conf") | ForEach-Object {
    if ($_ -match '^\s*([A-Z0-9_]+)\s*=(.*)$') { $conf[$Matches[1]] = $Matches[2].Trim().Trim('"') }
}
$user = if ($conf.PI_USER) { $conf.PI_USER } else { "jarvis-admin" }
$pihost = if ($conf.PI_HOSTNAME) { "$($conf.PI_HOSTNAME).local" } else { "car-jarvis.local" }
$target = "$user@$pihost"

Write-Host "Copying the cookies to $target ..."
ssh -n $target "umask 077 && mkdir -p ~/.yt-cookies"
scp $Cookies "${target}:.yt-cookies/cookies.txt"
if ($LASTEXITCODE -ne 0) { Write-Host "The copy failed." -ForegroundColor Red; exit 1 }

Write-Host "Installing them (type the Pi password at [sudo] password; nothing shows while you type)..." -ForegroundColor Cyan
ssh -t $target 'sudo install -d -m 2770 -o jarvis -g jarvis /var/lib/car-jarvis/youtube && sudo install -m 660 -o jarvis -g jarvis ~/.yt-cookies/cookies.txt /var/lib/car-jarvis/youtube/cookies.txt; s=$?; rm -rf ~/.yt-cookies; exit $s'
if ($LASTEXITCODE -eq 0) {
    Write-Host "Done. Try: hey Jarvis, play my subscriptions. You can close this window." -ForegroundColor Green
} else {
    Write-Host "It did not install (exit $LASTEXITCODE). Tell Claude what the window says above." -ForegroundColor Red
}
