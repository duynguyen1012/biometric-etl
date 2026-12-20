param(
    [int]$Days = 70,
    [switch]$Force
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$DataDir = Join-Path $RepoRoot "data"
if (-not (Test-Path $DataDir)) {
    New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
}

$LogPath = Join-Path $DataDir "scheduled_sync.log"
$StampFile = Join-Path $DataDir "last_scheduled_sync_date.txt"
$PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"

function Write-SyncLog([string]$Message) {
    $ts = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss zzz")
    Add-Content -Path $LogPath -Value "[$ts] $Message" -Encoding UTF8
}

# Keep local scheduled_sync.log compact (< 200 KB) by retaining the latest 400 lines
if ((Test-Path $LogPath) -and ((Get-Item $LogPath).Length -gt 204800)) {
    $TailLines = Get-Content -Path $LogPath -Tail 400 -Encoding UTF8
    Set-Content -Path $LogPath -Value $TailLines -Encoding UTF8
}

$TodayKey = (Get-Date).ToString("yyyy-MM-dd")
if (-not $Force -and (Test-Path $StampFile)) {
    $LastSynced = (Get-Content -Path $StampFile -Raw -ErrorAction SilentlyContinue).Trim()
    if ($LastSynced -eq $TodayKey) {
        Write-SyncLog "Skipped duplicate trigger: already synced successfully today ($TodayKey)."
        exit 0
    }
}

if (-not (Test-Path $PythonExe)) {
    Write-SyncLog "ERROR: Virtualenv Python not found at $PythonExe"
    exit 1
}

# Wait up to 45s for internet (both Intervals.icu & Google APIs) after wake/logon
$NetReady = $false
for ($attempt = 1; $attempt -le 9; $attempt++) {
    try {
        $null = [System.Net.Dns]::GetHostAddresses("intervals.icu")
        $null = [System.Net.Dns]::GetHostAddresses("www.googleapis.com")
        $NetReady = $true
        break
    } catch {
        Start-Sleep -Seconds 5
    }
}

if (-not $NetReady) {
    Write-SyncLog "WARNING: Network DNS not ready after 45s wait; aborting without locking today's stamp."
    exit 2
}

Write-SyncLog "Starting scheduled Biometric ETL sync (--days $Days)..."
Push-Location $RepoRoot
try {
    $PrevEAP = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    cmd.exe /c "`"$PythonExe`" -m src.main --days $Days >> `"$LogPath`" 2>&1"
    $ExitCode = $LASTEXITCODE
    $ErrorActionPreference = $PrevEAP
} finally {
    Pop-Location
}

if ($ExitCode -eq 0) {
    Set-Content -Path $StampFile -Value $TodayKey -NoNewline -Encoding UTF8
    Write-SyncLog "SUCCESS: Synced Intervals.icu -> SQLite -> Google Drive for $TodayKey."
    exit 0
} else {
    Write-SyncLog "ERROR: Pipeline exited with code $ExitCode (stamp not updated so retry remains eligible)."
    exit $ExitCode
}
