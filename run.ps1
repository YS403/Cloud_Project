# StoryCloud - run it on Windows (PowerShell).
#
#   .\run.ps1            start everything and open the app      (same as: .\run.ps1 start)
#   .\run.ps1 mock       start with the FAKE model (fast, no 0.8 GB download, placeholder text)
#   .\run.ps1 stop       stop everything (your stories are kept)
#   .\run.ps1 status     show what is running
#   .\run.ps1 logs       follow the agents' logs (Ctrl+C to leave)
#   .\run.ps1 reset      stop and DELETE all data (stories, model download) - asks first
#
# If PowerShell refuses to run scripts, use:  powershell -ExecutionPolicy Bypass -File .\run.ps1
# or just double-click start.bat.
# Needs: Docker Desktop, about 6 GB free RAM, 5 GB disk.
param([string]$Action = "start")
$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot
$Url = "http://localhost:8080"

function Say($text) { Write-Host "== $text" -ForegroundColor Yellow }

function Need-Docker {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Write-Host "Docker is not installed. Install Docker Desktop: https://www.docker.com/products/docker-desktop/" -ForegroundColor Red; exit 1
    }
    docker info *> $null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Docker is installed but not running. Start Docker Desktop, wait until it says 'running', then try again." -ForegroundColor Red; exit 1
    }
}

function Make-Env {
    if (-not (Test-Path ".env")) {
        Say "first run: creating .env (settings + a random database password)"
        $chars = [char[]]"ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
        $pass = -join (1..24 | ForEach-Object { $chars | Get-Random })
        (Get-Content ".env.example") -replace '^POSTGRES_PASSWORD=.*', "POSTGRES_PASSWORD=$pass" |
            Set-Content -Path ".env" -Encoding ascii
    }
}

function Set-Mode($mode) {
    $lines = Get-Content ".env"
    if ($lines -match '^LLM_PROVIDER=') { $lines = $lines -replace '^LLM_PROVIDER=.*', "LLM_PROVIDER=$mode" }
    else { $lines += "LLM_PROVIDER=$mode" }
    $lines | Set-Content -Path ".env" -Encoding ascii
}

function Start-App($mode) {
    Need-Docker; Make-Env; Set-Mode $mode
    if ($mode -eq "ollama") { Say "starting StoryCloud with the real AI model (first time: builds images + downloads ~0.8 GB, allow 5-15 min)" }
    else { Say "starting StoryCloud in MOCK mode (no real model: agents write placeholder text, but everything else is real)" }
    docker compose up -d --build --scale api=2
    Say "waiting for the app to answer at $Url ..."
    for ($i = 0; $i -lt 120; $i++) {
        try { if ((Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 3).StatusCode -eq 200) { break } } catch { }
        Start-Sleep -Seconds 3
    }
    Write-Host ""
    Write-Host "StoryCloud is running: $Url" -ForegroundColor Green
    Write-Host "  1. Pick a nickname (top right), start a story on the home page."
    Write-Host "  2. Watch each agent work in its own box; talk to them in the chat"
    Write-Host "     (e.g. 'Sam is 6ft tall', 'Next, the lights go out', 'Who is Mark?')."
    Write-Host "  3. Stop with:  .\run.ps1 stop"
    Start-Process $Url
}

switch ($Action) {
    "start"  { Start-App "ollama" }
    "mock"   { Start-App "mock" }
    "stop"   { Need-Docker; Say "stopping (data is kept)"; docker compose stop; Write-Host "stopped. Start again with .\run.ps1" -ForegroundColor Green }
    "status" { Need-Docker; docker compose ps --format "table {{.Service}}`t{{.Status}}" }
    "logs"   { Need-Docker; docker compose logs -f --tail 20 orchestrator plot-agent critic-agent host-agent persona-agent }
    "reset"  {
        Need-Docker
        $ok = Read-Host "This DELETES every story and the downloaded model. Type yes to continue"
        if ($ok -eq "yes") { docker compose down -v; Write-Host "all data deleted." -ForegroundColor Green } else { Write-Host "cancelled" }
    }
    default  { Get-Content $PSCommandPath | Select-Object -Skip 1 -First 11 }
}
