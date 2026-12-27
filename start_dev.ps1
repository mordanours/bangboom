$ErrorActionPreference = "Stop"

$Root = $PSScriptRoot
$BackendUrl = "http://127.0.0.1:8000/api/health"
$FrontendUrl = "http://localhost:5173"

function Test-PortOpen {
    param([int]$Port)
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $client.BeginConnect("127.0.0.1", $Port, $null, $null)
        $wait = $iar.AsyncWaitHandle.WaitOne(250, $false)
        if ($wait -and $client.Connected) {
            $client.EndConnect($iar)
            return $true
        }
        return $false
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

Write-Host "========================================" -ForegroundColor DarkGray
Write-Host "   Personal Mini-Muse Launcher" -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor DarkGray

# 1. Start Backend if port 8000 is not already listening
if (Test-PortOpen -Port 8000) {
    Write-Host "[OK] Backend already running (http://127.0.0.1:8000)" -ForegroundColor Green
} else {
    Write-Host "[..] Starting Backend (http://127.0.0.1:8000)..." -ForegroundColor Cyan
    Start-Process -FilePath "powershell.exe" -WindowStyle Minimized -ArgumentList @(
        "-NoExit",
        "-Command",
        "`$Host.UI.RawUI.WindowTitle = 'Mini-Muse Backend (8000)'; Set-Location '$Root\backend'; .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload"
    )
}

# 2. Start Frontend if port 5173 is not already listening
if (Test-PortOpen -Port 5173) {
    Write-Host "[OK] Frontend already running (http://localhost:5173)" -ForegroundColor Green
} else {
    Write-Host "[..] Starting Frontend (http://localhost:5173)..." -ForegroundColor Green
    Start-Process -FilePath "powershell.exe" -WindowStyle Minimized -ArgumentList @(
        "-NoExit",
        "-Command",
        "`$Host.UI.RawUI.WindowTitle = 'Mini-Muse Frontend (5173)'; Set-Location '$Root\frontend'; pnpm dev"
    )
}

# 3. Wait until both services respond (up to 25s)
Write-Host "[..] Waiting for services..." -ForegroundColor Yellow
$deadline = (Get-Date).AddSeconds(25)
$backendReady = $false
$frontendReady = $false

while ((Get-Date) -lt $deadline) {
    if (-not $backendReady) {
        try {
            $r = Invoke-WebRequest -Uri $BackendUrl -UseBasicParsing -TimeoutSec 2
            if ($r.StatusCode -eq 200) { $backendReady = $true }
        } catch {}
    }
    if (-not $frontendReady) {
        $frontendReady = Test-PortOpen -Port 5173
    }
    if ($backendReady -and $frontendReady) { break }
    Start-Sleep -Milliseconds 500
}

if ($backendReady -and $frontendReady) {
    Write-Host "[OK] Ready! Opening browser..." -ForegroundColor Green
} else {
    if (-not $backendReady) { Write-Host "[!] Backend is still starting (check minimized Backend window)" -ForegroundColor DarkYellow }
    if (-not $frontendReady) { Write-Host "[!] Frontend is still starting (check minimized Frontend window)" -ForegroundColor DarkYellow }
}

Start-Process $FrontendUrl
Start-Sleep -Milliseconds 800
