<#
.SYNOPSIS
  Agent Task Inbox - Windows Node Uninstaller
#>
param([switch]$PurgeData)

$InstallDir = if ($env:TASK_INBOX_INSTALL_DIR) { $env:TASK_INBOX_INSTALL_DIR } else { Join-Path $env:USERPROFILE ".gemini\config\plugins\task-inbox" }
$DataDir = if ($env:TASK_INBOX_DATA_DIR) { $env:TASK_INBOX_DATA_DIR } else { Join-Path $env:USERPROFILE ".gemini\antigravity\plugin_data\task-inbox" }
$TaskName = "AgentTaskInboxNode"

Write-Host "[task-inbox] Stopping node process and scheduled task..."
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process -Filter "Name like 'python%.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like "*task-inbox*http_server.py*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

if (Test-Path $InstallDir) {
    Remove-Item -Path $InstallDir -Recurse -Force
    Write-Host "[task-inbox] Removed $InstallDir"
}

if ($PurgeData -and (Test-Path $DataDir)) {
    Remove-Item -Path $DataDir -Recurse -Force
    Write-Host "[task-inbox] Purged $DataDir"
} else {
    Write-Host "[task-inbox] Kept local state in $DataDir (re-run with -PurgeData to remove)"
}

Write-Host "[task-inbox] Windows node uninstalled."
