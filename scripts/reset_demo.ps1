# Resets the demo so the scenario can be played again from the start.
#   - stops simulator.py and subscriber.py if they are running (simulator first)
#   - deletes the ingested data: data\received.db (+ -wal/-shm), simulator position, logs
#   - keeps data\source.db (the dataset), the broker and the dashboard running
#
# Usage (project folder):
#   powershell -ExecutionPolicy Bypass -File scripts\reset_demo.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\reset_demo.ps1 -Regenerate   # also rebuild source.db
param([switch]$Regenerate)

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Stop-ProjectScript([string]$name) {
    $procs = Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
        Where-Object { $_.CommandLine -like "*$name*" }
    foreach ($p in $procs) {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    }
    if ($procs) { Write-Host "Stopped $name" } else { Write-Host "$name was not running" }
}

# Simulator first, so nothing new is queued for the subscriber while it stops.
Stop-ProjectScript "simulator.py"
Stop-ProjectScript "subscriber.py"
Start-Sleep -Seconds 1

$targets = @("data\received.db", "data\received.db-wal", "data\received.db-shm",
             "data\simulator_state.json", "logs")
foreach ($t in $targets) {
    if (-not (Test-Path $t)) { continue }
    $deleted = $false
    for ($i = 0; $i -lt 5 -and -not $deleted; $i++) {
        try {
            Remove-Item $t -Recurse -Force -ErrorAction Stop
            $deleted = $true
        } catch {
            Start-Sleep -Milliseconds 500   # the dashboard may be reading the file this instant
        }
    }
    if ($deleted) { Write-Host "Deleted $t" } else { Write-Warning "Could not delete $t - is something still using it?" }
}

if ($Regenerate) {
    & ".\.venv\Scripts\python.exe" generate_data.py
}

Write-Host ""
Write-Host "Reset done. Start again in this order (broker and dashboard can stay open):"
Write-Host "  1) python subscriber.py"
Write-Host "  2) python simulator.py --reset"
