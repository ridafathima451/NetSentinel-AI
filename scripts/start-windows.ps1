# NetSentinel AI - PowerShell Startup Script
$ErrorActionPreference = "Stop"
$WorkspaceRoot = Split-Path -Parent $PSScriptRoot
$BackendDir = Join-Path $WorkspaceRoot "backend"
$FrontendDir = Join-Path $WorkspaceRoot "frontend"
$Python = Join-Path $BackendDir ".venv\Scripts\python.exe"

function Assert-ProjectListener([int]$Port, [string]$ExpectedName, [string]$CommandPattern) {
    $processIds = @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique)
    foreach ($processId in $processIds) {
        $process = Get-CimInstance Win32_Process -Filter "ProcessId = $processId" -ErrorAction SilentlyContinue
        if (-not $process) {
            if ($Port -eq 8000) {
                $health = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/health" -TimeoutSec 3
                if ($health.service -eq "NetSentinel AI" -and
                    $health.status -eq "online" -and
                    $health.database_connected) {
                    Write-Host "Reusing the backend after its health response verified the service identity." -ForegroundColor Green
                    continue
                }
            }
            throw "Port $Port has listener PID $processId, but its owner could not be verified. No process was stopped or started."
        }
        $command = [string]$process.CommandLine
        if ($process.Name -ne $ExpectedName -or
            $command -notlike "*$WorkspaceRoot*" -or
            $command -notmatch $CommandPattern) {
            throw "Port $Port is occupied by PID $($process.ProcessId), which is not a verified NetSentinel $ExpectedName process. No process was stopped."
        }
    }
    return $processIds.Count -gt 0
}

if (-not (Test-Path $Python)) {
    throw "Python virtual environment not found at $Python. Create backend\.venv and install backend\requirements.txt with -c backend\constraints.txt first."
}
if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
    throw "Frontend dependencies are missing. Run 'npm ci' from the frontend directory first."
}

Write-Host "NetSentinel AI startup" -ForegroundColor Cyan

if (Assert-ProjectListener 8000 "python.exe" "uvicorn") {
    Write-Host "Reusing the existing NetSentinel backend on port 8000." -ForegroundColor Green
} else {
    $backendCommand = "Set-Location -LiteralPath '$BackendDir'; & '$Python' -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload"
    Start-Process powershell -ArgumentList "-NoExit", "-NoProfile", "-Command", $backendCommand
    Write-Host "Started backend at http://127.0.0.1:8000" -ForegroundColor Green
}

if (Assert-ProjectListener 5173 "node.exe" "vite") {
    Write-Host "Reusing the existing NetSentinel frontend on port 5173." -ForegroundColor Green
} else {
    $frontendCommand = "Set-Location -LiteralPath '$FrontendDir'; npm.cmd run dev"
    Start-Process powershell -ArgumentList "-NoExit", "-NoProfile", "-Command", $frontendCommand
    Write-Host "Started frontend at http://localhost:5173" -ForegroundColor Green
}

Write-Host "Frontend:  http://localhost:5173 (LAN: http://<LAN-IP>:5173)" -ForegroundColor Yellow
Write-Host "Backend:   http://127.0.0.1:8000" -ForegroundColor Yellow
Write-Host "Health:    http://127.0.0.1:8000/api/health" -ForegroundColor Yellow
