param([Parameter(Mandatory=$true)][string]$Path)
$ErrorActionPreference = 'Stop'
try {
    $context = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'delivery-context.json') -Raw | ConvertFrom-Json
    $raw = Get-Content -LiteralPath $Path -Raw -Encoding utf8
    if (-not (Test-Json -Json $raw -SchemaFile (Join-Path $PSScriptRoot 'delivery.schema.json') -ErrorAction Stop)) {
        throw 'Delivery does not match the maintained schema'
    }
    $delivery = $raw | ConvertFrom-Json
    if ($delivery.task_id -ne $context.task_id -or $delivery.attempt_id -ne $context.attempt_id) {
        throw 'Delivery task_id/attempt_id does not match this attempt'
    }
    @{valid=$true;task_id=$delivery.task_id;attempt_id=$delivery.attempt_id} | ConvertTo-Json -Compress
    exit 0
} catch {
    @{valid=$false;message=$_.Exception.Message} | ConvertTo-Json -Compress
    exit 1
}
