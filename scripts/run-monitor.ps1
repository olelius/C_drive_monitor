[CmdletBinding()]
param(
    [switch]$ForceFull
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$VenvPython = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$ConfigPath = Join-Path $ProjectRoot 'config\monitor.json'
$LogDirectory = Join-Path $ProjectRoot 'logs'

if (-not (Test-Path -LiteralPath $ProjectRoot -PathType Container)) {
    throw "Project directory is unavailable: $ProjectRoot"
}

if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
    throw 'Project Python environment is missing. Run scripts\setup.ps1 first.'
}

if (-not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) {
    throw "Monitor configuration is missing: $ConfigPath"
}

if (-not (Test-Path -LiteralPath $LogDirectory -PathType Container)) {
    New-Item -ItemType Directory -Path $LogDirectory | Out-Null
}

$env:PYTHONPATH = Join-Path $ProjectRoot 'src'
$Arguments = @('-m', 'cdrive_monitor', '--config', $ConfigPath)
if ($ForceFull) {
    $Arguments += '--force-full'
}

Push-Location $ProjectRoot
try {
    & $VenvPython @Arguments
    exit $LASTEXITCODE
}
catch {
    $Timestamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
    $BootstrapLog = Join-Path $LogDirectory ('bootstrap-' + (Get-Date -Format 'yyyy-MM-dd') + '.log')
    Add-Content -LiteralPath $BootstrapLog -Encoding UTF8 -Value "$Timestamp $($_.Exception.Message)"
    throw
}
finally {
    Pop-Location
}
