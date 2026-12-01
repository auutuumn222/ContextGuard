[CmdletBinding()]
param(
    [switch] $Offline,
    [switch] $FakeGovernance,
    [ValidateRange(1,100)][int] $MaxRequests = 100,
    [ValidateRange(1024,65535)][int] $ApiPort = 8765,
    [ValidateRange(1024,65535)][int] $WebPort = 8501,
    [ValidatePattern('^web-demo[A-Za-z0-9_-]*$')][string] $Workspace = 'web-demo'
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$python = Join-Path $root '.venv/Scripts/python.exe'
if (!(Test-Path -LiteralPath $python -PathType Leaf)) {
    throw '缺少项目 .venv。请按 README 同步锁定的 retrieval、embedding 和 web extras。'
}
if ($FakeGovernance -and !$Offline) {
    throw '-FakeGovernance 需要 -Offline。'
}
$startArgs = @('--api-port', $ApiPort, '--web-port', $WebPort, '--workspace', $Workspace,
               '--max-requests', $MaxRequests)
if ($Offline) { $startArgs += '--offline' }
if ($FakeGovernance) { $startArgs += '--fake-governance' }
Push-Location $root
try {
    & $python -m app.launch @startArgs
    if ($LASTEXITCODE -ne 0) { throw "Web Demo 退出码 $LASTEXITCODE" }
}
finally {
    Pop-Location
}
