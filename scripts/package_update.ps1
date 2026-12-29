$ErrorActionPreference = 'Stop'

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$zipPath = Join-Path $projectRoot 'wenye_ai_update.zip'
$staging = Join-Path ([System.IO.Path]::GetTempPath()) ("wenye_ai_update_" + [guid]::NewGuid().ToString('N'))
$includeRoots = @('app', 'frontend', 'docs', 'scripts', 'tests', 'skill_definitions', 'resources/knowledge/ich_archive', 'resources/knowledge/terminology')
$includeFiles = @('README.md', 'pyproject.toml', 'uv.lock', 'Dockerfile', 'docker-compose.yml', '.env.example', 'resources/manifest.json')
$publishedPermissions = @('published', '公开资料', '公开', '已授权')
$verifiedStatuses = @('PASSED', '已核验', '通过', 'published')
$excludedParts = @('node_modules', 'dist', '__pycache__', '.pytest_cache', '.mypy_cache', '.venv', '.uv-cache', 'storage', '.data')

try {
    New-Item -ItemType Directory -Path $staging -Force | Out-Null
    $files = @()
    foreach ($root in $includeRoots) {
        $path = Join-Path $projectRoot $root
        if (Test-Path -LiteralPath $path) { $files += Get-ChildItem -LiteralPath $path -Force -Recurse -File }
    }
    foreach ($name in $includeFiles) {
        $path = Join-Path $projectRoot $name
        if (Test-Path -LiteralPath $path) { $files += Get-Item -LiteralPath $path }
    }
    $manifestPath = Join-Path $projectRoot 'resources/manifest.json'
    if (Test-Path -LiteralPath $manifestPath) {
        $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
        foreach ($resource in $manifest.resources) {
            # The manifest is the publication allowlist.  Only enabled,
            # published and verified resources may enter a deployment ZIP;
            # this also covers newly added literature without hard-coded IDs.
            if (-not [bool]$resource.enabled) { continue }
            if ($publishedPermissions -notcontains [string]$resource.permission_status) { continue }
            if ($verifiedStatuses -notcontains [string]$resource.verification_status) { continue }
            $path = Join-Path $projectRoot (Join-Path 'resources' $resource.relative_path)
            if (Test-Path -LiteralPath $path) { $files += Get-Item -LiteralPath $path }
        }
    }
    foreach ($file in $files) {
        $relative = $file.FullName.Substring($projectRoot.Length).TrimStart([char]92, [char]47)
        $parts = $relative -split '[\\/]'
        if ($parts | Where-Object { $excludedParts -contains $_ -or $_ -like '*.egg-info' -or $_ -eq '.env' -or $_ -like '*.zip' -or $_ -like '*.pyc' }) { continue }
        $target = Join-Path $staging $relative
        New-Item -ItemType Directory -Path (Split-Path -Parent $target) -Force | Out-Null
        Copy-Item -LiteralPath $file.FullName -Destination $target
    }
    if (Test-Path -LiteralPath $zipPath) { Remove-Item -LiteralPath $zipPath -Force }
    Compress-Archive -Path (Join-Path $staging '*') -DestinationPath $zipPath -CompressionLevel Optimal
    Get-Item -LiteralPath $zipPath | Select-Object FullName, Length
}
finally {
    if (Test-Path -LiteralPath $staging) { Remove-Item -LiteralPath $staging -Recurse -Force }
}
