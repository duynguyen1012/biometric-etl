param(
    [int]$Days = 90,
    [int]$CooldownHours = 4,
    [switch]$Force
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$DataDir = Join-Path $RepoRoot "data"
if (-not (Test-Path $DataDir)) {
    New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
}

$LogPath = Join-Path $DataDir "scheduled_sync.log"
$StampFile = Join-Path $DataDir "last_scheduled_sync_utc.txt"
$LockFile = Join-Path $DataDir "scheduled_sync.lock"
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

# Guard against overlapping sync invocations (ignore stale locks older than 20 minutes)
if (Test-Path $LockFile) {
    $LockAge = (Get-Date) - (Get-Item $LockFile).LastWriteTime
    if ($LockAge.TotalMinutes -lt 20) {
        Write-SyncLog ("Skipped overlapping trigger: active lockfile age {0:N1} min." -f $LockAge.TotalMinutes)
        exit 0
    }
    Write-SyncLog ("Removing stale lockfile older than 20 min ({0:N1} min)." -f $LockAge.TotalMinutes)
    Remove-Item -Path $LockFile -Force -ErrorAction SilentlyContinue
}

# Cooldown check (default 4h so morning 07:30 + evening 21:30 both run cleanly)
if (-not $Force -and (Test-Path $StampFile)) {
    $RawStamp = (Get-Content -Path $StampFile -Raw -ErrorAction SilentlyContinue).Trim()
    $LastUtc = [datetime]::MinValue
    if ([datetime]::TryParse($RawStamp, [System.Globalization.CultureInfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::RoundtripKind, [ref]$LastUtc)) {
        $ElapsedHours = ([datetime]::UtcNow - $LastUtc.ToUniversalTime()).TotalHours
        if ($ElapsedHours -lt $CooldownHours) {
            Write-SyncLog ("Skipped duplicate trigger: last sync succeeded {0:N2}h ago (< {1}h cooldown)." -f $ElapsedHours, $CooldownHours)
            exit 0
        }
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
    Write-SyncLog "WARNING: Network DNS not ready after 45s wait; aborting without updating cooldown stamp."
    exit 2
}

Set-Content -Path $LockFile -Value ([datetime]::UtcNow.ToString("o")) -NoNewline -Encoding UTF8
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
    Remove-Item -Path $LockFile -Force -ErrorAction SilentlyContinue
}

if ($ExitCode -eq 0) {
    Set-Content -Path $StampFile -Value ([datetime]::UtcNow.ToString("o")) -NoNewline -Encoding UTF8
    Write-SyncLog "SUCCESS: Synced Intervals.icu -> SQLite -> Google Drive (--days $Days)."
    exit 0
} else {
    Write-SyncLog "ERROR: Pipeline exited with code $ExitCode (cooldown stamp not updated so retry remains eligible)."
    exit $ExitCode
}
