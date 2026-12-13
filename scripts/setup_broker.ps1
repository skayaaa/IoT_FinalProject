# Creates mosquitto/passwords.txt (hashed) from the accounts in .env.
# Run once from the project root:  powershell -ExecutionPolicy Bypass -File scripts\setup_broker.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$passwd = (Get-Command mosquitto_passwd -ErrorAction SilentlyContinue).Source
if (-not $passwd) { $passwd = "C:\Program Files\mosquitto\mosquitto_passwd.exe" }
if (-not (Test-Path $passwd)) { throw "mosquitto_passwd not found - install Eclipse Mosquitto first." }
if (-not (Test-Path ".env")) { throw ".env not found - copy .env.example to .env and set passwords." }

$envVars = @{}
Get-Content .env | Where-Object { $_ -match '^\s*[^#].*=' } | ForEach-Object {
    $k, $v = $_ -split '=', 2
    $envVars[$k.Trim()] = $v.Trim()
}

$file = "mosquitto\passwords.txt"
if (Test-Path $file) { Remove-Item $file }
New-Item -ItemType File $file | Out-Null
New-Item -ItemType Directory -Force "mosquitto\data" | Out-Null

foreach ($role in "SIMULATOR", "INGESTOR", "DASHBOARD") {
    $user = $envVars["MQTT_${role}_USER"]
    $pass = $envVars["MQTT_${role}_PASSWORD"]
    if (-not $user -or -not $pass) { throw "MQTT_${role}_USER / _PASSWORD missing in .env" }
    & $passwd -b $file $user $pass
    Write-Host "Added broker account: $user"
}
Write-Host "Done. Start the broker with: scripts\start_broker.ps1"
