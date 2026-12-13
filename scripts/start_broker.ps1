# Starts Mosquitto in the foreground with the project configuration (verbose log).
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$mosq = (Get-Command mosquitto -ErrorAction SilentlyContinue).Source
if (-not $mosq) { $mosq = "C:\Program Files\mosquitto\mosquitto.exe" }
New-Item -ItemType Directory -Force "mosquitto\data" | Out-Null
& $mosq -c mosquitto\mosquitto.conf -v
