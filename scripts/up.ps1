# Bring up the local Herdr workspace used by Conductor.
# Safe to run again: it reuses the "conductor" workspace and refreshes .conductor/config.toml.

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Herdr = Join-Path $Root "third_party\herdr\current\herdr.exe"
if (-not (Test-Path -LiteralPath $Herdr)) {
    throw "找不到项目内的 Herdr: $Herdr"
}

function Read-HerdrJson {
    param([Parameter(ValueFromRemainingArguments = $true)][string[]]$HerdrArgs)
    $raw = & $Herdr @HerdrArgs
    if ($LASTEXITCODE -ne 0) {
        throw "herdr $($HerdrArgs -join ' ') 失败"
    }
    $text = ($raw | Out-String).Trim()
    if (-not $text) {
        throw "herdr $($HerdrArgs -join ' ') 没有输出"
    }
    return $text | ConvertFrom-Json
}

$status = & $Herdr status | Out-String
if ($status -notmatch "status: running") {
    Start-Process -FilePath $Herdr -ArgumentList "server" -WorkingDirectory $Root -WindowStyle Hidden
    $ready = $false
    foreach ($attempt in 1..20) {
        Start-Sleep -Milliseconds 250
        $status = & $Herdr status | Out-String
        if ($status -match "status: running") {
            $ready = $true
            break
        }
    }
    if (-not $ready) {
        throw "Herdr server 没有在预期时间内启动"
    }
}

$workspaceList = Read-HerdrJson workspace list
$workspace = $workspaceList.result.workspaces | Where-Object { $_.label -eq "conductor" } | Select-Object -First 1
if (-not $workspace) {
    $created = Read-HerdrJson workspace create --cwd $Root --label conductor --no-focus
    $workspace = $created.result.workspace
}

$paneList = Read-HerdrJson pane list
$panes = @($paneList.result.panes | Where-Object { $_.workspace_id -eq $workspace.workspace_id })
$shell = $panes | Where-Object { $_.label -eq "shell" } | Select-Object -First 1
$worker = $panes | Where-Object { $_.label -eq "dsh" } | Select-Object -First 1

if (-not $shell) {
    $shell = $panes | Select-Object -First 1
    if (-not $shell) {
        throw "conductor 工作区里没有 pane"
    }
    & $Herdr pane rename $shell.pane_id shell | Out-Null
}

if (-not $worker) {
    $split = Read-HerdrJson pane split --pane $shell.pane_id --direction right --ratio 0.5 --cwd $Root --no-focus
    $workerId = $split.result.pane.pane_id
    & $Herdr pane rename $workerId dsh | Out-Null
    $worker = [pscustomobject]@{ pane_id = $workerId; tab_id = $shell.tab_id }
}

if ($shell.tab_id) {
    & $Herdr tab rename $shell.tab_id bridge | Out-Null
}

$conductorDir = Join-Path $Root ".conductor"
New-Item -ItemType Directory -Force -Path $conductorDir | Out-Null
$configPath = Join-Path $conductorDir "config.toml"
$env:CONDUCTOR_UP_CONFIG = $configPath
$env:CONDUCTOR_UP_HERDR = $Herdr
try {
    @'
import os, re, json
from pathlib import Path
from conductor.config import DEFAULT_CONFIG
p = Path(os.environ['CONDUCTOR_UP_CONFIG'])
s = p.read_text(encoding='utf-8') if p.exists() else DEFAULT_CONFIG
line = 'herdr_bin = ' + json.dumps(os.environ['CONDUCTOR_UP_HERDR'])
if re.search(r'(?m)^herdr_bin\s*=', s):
    s = re.sub(r'(?m)^herdr_bin\s*=.*$', lambda _: line, s)
else:
    s += '\n' + line + '\n'
p.write_text(s, encoding='utf-8')
'@ | & (Join-Path $Root ".venv\Scripts\python.exe") -
    if ($LASTEXITCODE -ne 0) { throw "更新 Herdr 路径失败" }
} finally {
    Remove-Item Env:CONDUCTOR_UP_CONFIG, Env:CONDUCTOR_UP_HERDR -ErrorAction SilentlyContinue
}

Write-Output "workspace=$($workspace.workspace_id) shell=$($shell.pane_id) dsh=$($worker.pane_id)"
Write-Output "CLI tasks allocate isolated panes; DSH Desktop uses its native plugin. Existing policies were preserved."
