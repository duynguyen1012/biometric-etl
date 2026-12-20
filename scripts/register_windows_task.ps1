param(
    [string]$TaskName = "BiometricETL-DailySync",
    [string]$DailyTime = "07:30"
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RunnerScript = Join-Path $PSScriptRoot "run_scheduled_sync.ps1"

$Action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$RunnerScript`"" `
    -WorkingDirectory $RepoRoot

$DailyTrigger = New-ScheduledTaskTrigger -Daily -At $DailyTime
$LogonTrigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$LogonTrigger.Delay = "PT30S"

$Settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -Hidden `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 5) `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 15)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger @($DailyTrigger, $LogonTrigger) `
    -Settings $Settings `
    -Description "Syncs Biometric & Multi-Sport ETL (Intervals.icu -> SQLite -> Google Drive) daily at 07:30 and on first logon of the day." `
    -Force | Out-Null

$Registered = Get-ScheduledTask -TaskName $TaskName
$Info = Get-ScheduledTaskInfo -TaskName $TaskName
Write-Output ("Registered Task '{0}' | State={1} | Hidden={2} | RestartCount={3} | StartWhenAvailable={4} | NextRunTime={5}" -f `
    $Registered.TaskName, $Registered.State, $Registered.Settings.Hidden, $Registered.Settings.RestartCount, $Registered.Settings.StartWhenAvailable, $Info.NextRunTime)
