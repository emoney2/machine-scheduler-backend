$ErrorActionPreference = "Stop"

# Installs the auto-digitizing doorbell on the office computer:
#  - a private Python environment with its one dependency
#  - the config file (from the example) if it doesn't exist yet
#  - the standing rules (CLAUDE.md, LESSONS.md) into the Drive work folder
#  - a Windows scheduled task that starts it at sign-in, runs it hidden,
#    and restarts it within a minute if it ever stops

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Venv = Join-Path $Root "agent-venv"
$Config = Join-Path $Root "digitizing_agent_config.json"
$Example = Join-Path $Root "digitizing_agent_config.example.json"

if (-not (Test-Path $Venv)) { py -3 -m venv $Venv }
& (Join-Path $Venv "Scripts\python.exe") -m pip install --quiet requests

if (-not (Test-Path $Config)) {
    Copy-Item $Example $Config
    Write-Host "Created $Config - put the agent token in it."
}

$WorkDir = (Get-Content $Config -Raw | ConvertFrom-Json).workDir
New-Item -ItemType Directory -Force -Path $WorkDir | Out-Null
foreach ($Name in "CLAUDE.md", "LESSONS.md") {
    $Target = Join-Path $WorkDir $Name
    if (-not (Test-Path $Target)) { Copy-Item (Join-Path $Root $Name) $Target }
}

$Pythonw = Join-Path $Venv "Scripts\pythonw.exe"
$Agent = Join-Path $Root "office_digitizing_agent.py"
$Action = New-ScheduledTaskAction -Execute $Pythonw -Argument "`"$Agent`" --config `"$Config`"" -WorkingDirectory $Root
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$Settings = New-ScheduledTaskSettingsSet `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -MultipleInstances IgnoreNew
$Principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName "JR Auto Digitizing" -Action $Action -Trigger $Trigger `
    -Settings $Settings -Principal $Principal -Force | Out-Null

# A second task re-launches it every 5 minutes; the agent exits at once if
# it's already running, so this only matters if it died without an error.
$Watch = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName "JR Auto Digitizing Watchdog" -Action $Action -Trigger $Watch `
    -Settings $Settings -Principal $Principal -Force | Out-Null

Start-ScheduledTask -TaskName "JR Auto Digitizing"
Write-Host "Installed. Log: $(Join-Path $Root 'digitizing_agent.log')"
