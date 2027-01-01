# Run once from the deployed release after migration. Reuse the web task identity.
param([string]$AppDir = 'C:\apps\portfolio-manager\current')
$ErrorActionPreference = 'Stop'
$workers = @{
    PortfolioManagerEquities = 'stream_ibkr_equities'
    PortfolioManagerBonds = 'stream_ibkr_bonds'
    PortfolioManagerPortfolio = 'stream_portfolio'
    PortfolioManagerHistory = 'rebuild_history'
    PortfolioManagerPaper = 'stream_paper_portfolio'
    PortfolioManagerOptions = 'stream_ibkr_options'
    PortfolioManagerFX = 'stream_ibkr_fx'
}
$web = Get-ScheduledTask -TaskPath '\' -TaskName 'PortfolioManagerDjango'
if ($web.Principal.LogonType -notin @('ServiceAccount', 'S4U', 'Interactive')) {
    throw 'Register manually under the web identity. Credentials are not copied.'
}
$python = Join-Path $AppDir '.venv\Scripts\python.exe'
if (!(Test-Path $python) -or !(Test-Path (Join-Path $AppDir 'portfolio\management\commands\rebuild_history.py'))) {
    throw 'History worker is missing'
}
$trigger = if ($web.Principal.LogonType -eq 'Interactive') {
    New-ScheduledTaskTrigger -AtLogOn -User $web.Principal.UserId
} else {
    New-ScheduledTaskTrigger -AtStartup
}
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$existing = @(Get-ScheduledTask -TaskPath '\')
foreach ($name in $workers.Keys) {
    $command = $workers[$name]
    if ($name -notin $existing.TaskName) {
        $action = New-ScheduledTaskAction -Execute $python -WorkingDirectory $AppDir -Argument "manage.py $command"
        Register-ScheduledTask -TaskName $name -TaskPath '\' -Action $action -Trigger $trigger -Settings $settings -Principal $web.Principal
        Start-ScheduledTask -TaskName $name -TaskPath '\'
    }
}
