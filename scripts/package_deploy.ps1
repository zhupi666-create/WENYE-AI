# Generate the deploy ZIP through the Python packer.
#
# Windows PowerShell 5.1's Compress-Archive writes entry names without the
# UTF-8 flag, so Linux `unzip` decodes Chinese file names as CP437 and every
# manifest-driven resource path breaks.  scripts/package_deploy.py keeps the
# same include/exclude rules but writes UTF-8 flagged entries.
$ErrorActionPreference = 'Stop'

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$venvPython = Join-Path $projectRoot '.venv\Scripts\python.exe'
$python = if (Test-Path -LiteralPath $venvPython) { $venvPython } else { 'python' }

& $python (Join-Path $projectRoot 'scripts\package_deploy.py')
if ($LASTEXITCODE -ne 0) { throw "package_deploy.py failed with exit code $LASTEXITCODE" }
