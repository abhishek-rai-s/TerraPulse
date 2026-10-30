# Registers a Windows Task Scheduler job that runs update.ps1 daily at [update] schedule_time (config\settings.toml) unless -Time is given.
# Task Scheduler is the OS: it runs even when the web app is closed, but not while the PC is off (StartWhenAvailable catches up after wake).
# Runs while you are logged on (no stored password). Remove: Unregister-ScheduledTask -TaskName TerraPulseUpdate
param([string]$Time, [string]$TaskName = "TerraPulseUpdate")
. "$PSScriptRoot\common.ps1"; Backend-Env
if (-not $Time) { $Time = (& $Py -m terrapulse.settings update.schedule_time).Trim() }
$script = Join-Path $PSScriptRoot "update.ps1"
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$script`"" -WorkingDirectory $Root
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 12) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Description "TerraPulse daily data update" -Force | Out-Null
Write-Host "Registered '$TaskName' daily at $Time. Test now: Start-ScheduledTask -TaskName $TaskName   (output: data\logs\terrapulse.log)"
