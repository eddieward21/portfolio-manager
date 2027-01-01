param([ValidateSet('prepare','stop','start')][string]$Mode, [string]$AppDir)
$ErrorActionPreference = 'Stop'
$name = 'PortfolioManagerDjango'
$workers = @{
    PortfolioManagerEquities = 'stream_ibkr_equities'
    PortfolioManagerBonds = 'stream_ibkr_bonds'
    PortfolioManagerPortfolio = 'stream_portfolio'
    PortfolioManagerHistory = 'rebuild_history'
    PortfolioManagerPaper = 'stream_paper_portfolio'
    PortfolioManagerOptions = 'stream_ibkr_options'
    PortfolioManagerFX = 'stream_ibkr_fx'
}
$exe = Join-Path $AppDir '.venv\Scripts\python.exe'
$tasks = @(Get-ScheduledTask -TaskPath '\' | Where-Object { $workers.ContainsKey($_.TaskName) })
foreach ($task in $tasks) {
    $action = @($task.Actions)
    if ($action.Count -ne 1 -or $action[0].Execute -ne $exe -or
        $action[0].WorkingDirectory -ne $AppDir -or
        $action[0].Arguments -ne "manage.py $($workers[$task.TaskName])") {
        throw "Unexpected existing task: $($task.TaskName)"
    }
}
if ($Mode -eq 'stop') {
    foreach ($task in $tasks) {
        Stop-ScheduledTask -InputObject $task
        $limit = (Get-Date).AddSeconds(30)
        while ((Get-ScheduledTask -TaskPath '\' -TaskName $task.TaskName).State -eq 'Running') {
            if ((Get-Date) -ge $limit) { throw "Worker did not stop: $($task.TaskName)" }
            Start-Sleep -Seconds 1
        }
    }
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
    foreach ($worker in $tasks) {
        if ($worker.State -eq 'Disabled') { throw "Disabled worker: $($worker.TaskName)" }
    }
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
      if ($response.StatusCode -eq 200) { break }
    } catch { Write-Host $_.Exception.Message }
  }
} while ((Get-Date) -lt $deadline)
if (!$response -or $response.StatusCode -ne 200) { throw 'Django health check failed' }

if ($tasks.Count -lt $workers.Count) { Write-Warning 'Run install_history.ps1 once as administrator to provision missing workers.' }
foreach ($worker in $tasks) {
    $command = $workers[$worker.TaskName]
    if (Test-Path (Join-Path $AppDir "portfolio\management\commands\$command.py")) {
        Start-ScheduledTask -InputObject $worker
    }
}
if ($tasks.Count) { Start-Sleep -Seconds 5 }
foreach ($key in $tasks.TaskName) {
    if ((Test-Path (Join-Path $AppDir "portfolio\management\commands\$($workers[$key]).py")) -and
        (Get-ScheduledTask -TaskPath '\' -TaskName $key).State -ne 'Running') {
        throw "Worker failed to start: $key"
    }
}
