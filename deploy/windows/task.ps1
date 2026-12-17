param([ValidateSet('prepare','stop','start')][string]$Mode, [string]$AppDir)
$ErrorActionPreference = 'Stop'
$name = 'PortfolioManagerDjango'
$python = Join-Path $AppDir '.venv\Scripts\python.exe'
if ($Mode -eq 'stop') {
    $existing = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue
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
  $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
  if ($identity.IsSystem) {
    throw 'Use a non-SYSTEM runner account for the Django task.'
  }
  $action = New-ScheduledTaskAction -Execute $python -WorkingDirectory $AppDir `
    -Argument '-m waitress --listen=127.0.0.1:8000 config.wsgi:application'
  $existing = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue
  Write-Host "Preparing $name as $($identity.Name)"
  if ($existing) {
    if ($existing.State -eq 'Disabled') { throw "$name is disabled." }
    $actions = @($existing.Actions)
    if ($actions.Count -ne 1) { throw "Unexpected actions for $name. Check Task Scheduler." }
    $old = $actions[0]
    if ($old.Execute -eq $python -and $old.WorkingDirectory -eq $AppDir -and $old.Arguments -eq $action.Arguments) {
      Write-Host 'Reusing configured task.'
      exit 0
    }
    # First migration from the old app path. Preserve the task identity and triggers.
    Set-ScheduledTask -TaskName $name -TaskPath '\' -Action $action | Out-Null
    exit 0
  }
  if ($identity.User.Value -in @('S-1-5-19', 'S-1-5-20')) {
    $principal = New-ScheduledTaskPrincipal -UserId $identity.Name -LogonType ServiceAccount
    $trigger = New-ScheduledTaskTrigger -AtStartup
  } else {
    $principal = New-ScheduledTaskPrincipal -UserId $identity.Name -LogonType Interactive
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $identity.Name
  }
  $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
  Register-ScheduledTask -TaskName $name -TaskPath '\' -Action $action `
    -Trigger $trigger -Settings $settings -Principal $principal -ErrorAction Stop | Out-Null
  exit 0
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
