$ErrorActionPreference = "Stop"
# 关掉 Invoke-WebRequest 的进度条，否则控制台会被刷屏。
$ProgressPreference = "SilentlyContinue"

$projectRoot = (Resolve-Path $PSScriptRoot).Path
$pythonPath = Join-Path $projectRoot ".venv\Scripts\python.exe"
$logDirectory = Join-Path $projectRoot ".data\logs"
$stdoutPath = Join-Path $logDirectory "uvicorn.stdout.log"
$stderrPath = Join-Path $logDirectory "uvicorn.stderr.log"

if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw "Python virtual environment not found: $pythonPath"
}

New-Item -ItemType Directory -Force -Path $logDirectory | Out-Null

$existing = netstat -ano | Select-String ":8000\s+.*LISTENING"
if (-not $existing) {
    Start-Process `
        -FilePath $pythonPath `
        -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000" `
        -WorkingDirectory $projectRoot `
        -WindowStyle Hidden `
        -RedirectStandardOutput $stdoutPath `
        -RedirectStandardError $stderrPath | Out-Null
}

# 首次启动要建库、同步技能注册表，2 核机器上可能十几秒，必须轮询而不是探一次就判死。
$deadline = (Get-Date).AddSeconds(90)
$lastError = ""
while ((Get-Date) -lt $deadline) {
    try {
        $response = Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 "http://127.0.0.1:8000/api/v1/health"
        if ($response.StatusCode -eq 200) {
            Write-Output ("SERVICE_READY http://localhost:8000/ STATUS=" + $response.StatusCode)
            Write-Output "API_DOCS http://localhost:8000/docs"
            exit 0
        }
    } catch {
        $lastError = $_.Exception.Message
    }
    Start-Sleep -Seconds 2
}

Write-Output ("SERVICE_FAILED CHECK_LOG=" + $stderrPath + " LAST_ERROR=" + $lastError)
if (Test-Path -LiteralPath $stderrPath) {
    Get-Content -LiteralPath $stderrPath -Tail 30
}
exit 1
