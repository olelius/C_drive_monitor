[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$VenvPython = Join-Path $ProjectRoot '.venv\Scripts\python.exe'

if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
    $PythonCommand = Get-Command python -ErrorAction Stop
    & $PythonCommand.Source -m venv (Join-Path $ProjectRoot '.venv')
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to create the project virtual environment. Exit code: $LASTEXITCODE"
    }
}

& $VenvPython -c "import sys; assert sys.version_info >= (3, 11), sys.version"
if ($LASTEXITCODE -ne 0) {
    throw 'CDriveMonitor requires Python 3.11 or newer.'
}

$RequiredDirectories = @(
    'data',
    'data\backups',
    'reports',
    'reports\history',
    'exports',
    'logs',
    'work'
)

foreach ($RelativePath in $RequiredDirectories) {
    $Directory = Join-Path $ProjectRoot $RelativePath
    if (-not (Test-Path -LiteralPath $Directory -PathType Container)) {
        New-Item -ItemType Directory -Path $Directory | Out-Null
    }
}

Write-Host "CDriveMonitor environment is ready: $VenvPython"
