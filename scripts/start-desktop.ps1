param([string]$Project = (Split-Path $PSScriptRoot -Parent))
$ErrorActionPreference = 'Stop'
$Root = Split-Path $PSScriptRoot -Parent
$Project = (Resolve-Path -LiteralPath $Project).Path
$Executable = Join-Path $Root '.run-data\desktop\app\ConductorDesktop.exe'
if (-not (Test-Path -LiteralPath $Executable)) { throw 'Build first: scripts/build-desktop.ps1 -Deploy' }
$Python = Join-Path $Root '.venv\Scripts\python.exe'
# Visible because this is the native interface requested by the user.
Start-Process -FilePath $Executable -ArgumentList @('--project', "`"$Project`"", '--python', "`"$Python`"", '--source', "`"$Root`"") -WorkingDirectory $Root -PassThru
