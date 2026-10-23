param([string]$Project = (Split-Path $PSScriptRoot -Parent), [int]$Port = 8766)
$ErrorActionPreference = 'Stop'
$Root = Split-Path $PSScriptRoot -Parent
$Project = (Resolve-Path -LiteralPath $Project).Path
$Python = Join-Path $Root '.venv\Scripts\python.exe'
$Data = Join-Path $Project '.conductor'
New-Item -ItemType Directory -Force -Path $Data | Out-Null
$Runtime = Join-Path $Data 'panel-runtime.json'
if (Test-Path -LiteralPath $Runtime) {
    $previous = Get-Content -LiteralPath $Runtime -Raw | ConvertFrom-Json
    if (Get-Process -Id $previous.pid -ErrorAction SilentlyContinue) {
        Write-Output "Panel process already exists: pid=$($previous.pid). Verify its original log; no second process was started."
        return
    }
}
$Stdout = Join-Path $Data 'panel.stdout.log'
$Stderr = Join-Path $Data 'panel.stderr.log'
$Process = Start-Process -FilePath $Python -ArgumentList @('-u', '-m', 'conductor.panel', '--project', "`"$Project`"", '--port', "$Port") -WorkingDirectory $Root -WindowStyle Hidden -RedirectStandardOutput $Stdout -RedirectStandardError $Stderr -PassThru
foreach ($attempt in 1..40) {
    Start-Sleep -Milliseconds 100
    if ($Process.HasExited) { throw (Get-Content -LiteralPath $Stderr -Raw) }
    $Url = Get-Content -LiteralPath $Stdout -ErrorAction SilentlyContinue | Where-Object { $_ -like 'http://127.0.0.1:*' } | Select-Object -First 1
    if ($Url) {
        @{pid=$Process.Id;url=$Url;project=$Project;port=$Port} | ConvertTo-Json | Set-Content -LiteralPath $Runtime -Encoding utf8
        Write-Output $Url
        return
    }
}
throw "Panel startup not confirmed. Inspect pid=$($Process.Id) and $Stderr; do not start a duplicate."
