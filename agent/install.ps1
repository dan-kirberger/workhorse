# Registers the desktop agent as a scheduled task that starts at logon, with no console window.
#   powershell -ExecutionPolicy Bypass -File agent\install.ps1            # install / update
#   powershell -ExecutionPolicy Bypass -File agent\install.ps1 -Remove    # uninstall
# Needs uv (https://docs.astral.sh/uv/). Settings come from the repo's .env (WORKHORSE_URL, WORKHORSE_TOKEN).
param([switch]$Remove)

$name = "workhorse-agent"
if ($Remove) {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Removed $name"
    exit 0
}

$script = Join-Path $PSScriptRoot "workhorse_agent.py"
$uvw = (Get-Command uvw -ErrorAction SilentlyContinue).Source
if (-not $uvw) { throw "uvw not found on PATH; install uv first" }

$action = New-ScheduledTaskAction -Execute $uvw -Argument "run --script `"$script`"" -WorkingDirectory (Split-Path $PSScriptRoot)
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings `
    -Description "Tells the workhorse GPU worker when a game is running" -Force | Out-Null
Start-ScheduledTask -TaskName $name
Write-Host "Installed and started $name (runs at logon). Check: curl http://localhost:8770/health"
