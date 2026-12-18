param([ValidateSet('prepare','stop','start')][string]$Mode, [string]$AppDir)
$ErrorActionPreference = 'Stop'
$name = 'PortfolioManagerDjango'
if ($Mode -eq 'stop') {
    $existing = Get-ScheduledTask -TaskName $name -TaskPath '\'
    if ($existing -and $existing.State -eq 'Running') {
        Stop-ScheduledTask -InputObject $existing
        $deadline = (Get-Date).AddSeconds(30)
        while ((Get-ScheduledTask -TaskName $name -TaskPath '\').State -eq 'Running') {
            if ((Get-Date) -ge $deadline) { throw 'Django did not stop' }
            Start-Sleep -Seconds 1
        }
    }
    exit 0
}
if ($Mode -eq 'prepare') {
    $existing = Get-ScheduledTask -TaskName $name -TaskPath '\'
    $actions = @($existing.Actions)
    if ($existing.State -eq 'Disabled' -or $actions.Count -ne 1 -or
        $actions[0].Arguments -ne '-m waitress --listen=127.0.0.1:8000 --trusted-proxy=127.0.0.1 --trusted-proxy-headers=x-forwarded-proto config.wsgi:application') {
        throw "Expected one enabled Waitress action for $name."
    }
    $root = Split-Path -Parent $AppDir
    foreach ($dir in @($AppDir, $root)) {
        $python = Join-Path $dir '.venv\Scripts\python.exe'
        if ($actions[0].Execute -eq $python -and $actions[0].WorkingDirectory -eq $dir) {
            if ($dir -eq $root) { Write-Output 'legacy' } else { Write-Output 'current' }
            exit 0
        }
    }
    throw "Unexpected executable or working directory for $name. Check its scheduled action."
}
Start-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction Stop

$deadline = (Get-Date).AddSeconds(45)
do {
  Start-Sleep -Seconds 2
  $task = Get-ScheduledTask -TaskName $name -TaskPath '\'
  if ($task.State -eq 'Running') {
    try {
      $response = Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 -Uri 'http://127.0.0.1:8000/dashboard/'
      if ($response.StatusCode -eq 200) { exit 0 }
    } catch { Write-Host $_.Exception.Message }
  }
} while ((Get-Date) -lt $deadline)
$info = Get-ScheduledTaskInfo -TaskName $name -TaskPath '\'
throw "Django did not respond. Task state: $($task.State), result: $($info.LastTaskResult)"
