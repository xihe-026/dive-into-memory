# Dive into Memory - launcher (PowerShell)
# Called by .bat wrapper

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) {
    Write-Host '[潜忆] 未找到运行环境，请改双击「启动潜忆.bat」运行（它会自动创建）' -ForegroundColor Red
    exit 1
}

# 1) Already running? open browser directly
try {
    $null = Invoke-WebRequest -Uri 'http://127.0.0.1:8010/api/library' -UseBasicParsing -TimeoutSec 2
    Write-Host '[潜忆] 服务已在运行，直接打开浏览器…' -ForegroundColor Cyan
    Start-Process 'http://127.0.0.1:8010/'
    exit 0
} catch {}

# 1.5) First run: download semantic model if missing (~718MB)
$modelBin = Join-Path $PSScriptRoot 'models\chinese-clip-vit-base-patch16\pytorch_model.bin'
$needModel = (-not (Test-Path $modelBin)) -or ((Get-Item $modelBin).Length -lt 100MB)
if ($needModel) {
    Write-Host '[潜忆] 首次运行：正在下载中文语义模型（约 718MB）…' -ForegroundColor Yellow
    Write-Host '       来源：hf-mirror.com，国内直连可用。'
    & $py -m pip install -q huggingface_hub -i https://pypi.tuna.tsinghua.edu.cn/simple
    & $py (Join-Path $PSScriptRoot 'download_model.py')
    if ($LASTEXITCODE -ne 0) {
    Write-Host '[潜忆] 模型下载失败。' -ForegroundColor Red
    Write-Host '       可手动重试：.venv\Scripts\python.exe download_model.py'
    Read-Host '按回车退出'
        exit 1
    }
}

# 2) Start uvicorn in background (minimized window)
Write-Host '[潜忆] 正在唤醒深海…首次启动要加载语义模型，请稍候。' -ForegroundColor Cyan
Write-Host '       冷启动约 30-90 秒，之后每次打开都很快。'

$proc = Start-Process -FilePath $py `
    -ArgumentList @('-m', 'uvicorn', 'app:app', '--host', '127.0.0.1', '--port', '8010') `
    -WorkingDirectory $PSScriptRoot `
    -WindowStyle Minimized `
    -PassThru

Write-Host "       uvicorn PID = $($proc.Id)"

# 3) Poll /api/library until ready
$tries = 0
$maxTries = 90
do {
    $tries++
    Start-Sleep -Seconds 3
    try {
        $null = Invoke-WebRequest -Uri 'http://127.0.0.1:8010/api/library' -UseBasicParsing -TimeoutSec 2
        Write-Host "`n[潜忆] 已就绪（$($tries * 3) 秒），正在打开浏览器…" -ForegroundColor Green
        Start-Process 'http://127.0.0.1:8010/'
        Write-Host '[潜忆] 服务运行在一个最小化的窗口里，关掉那个窗口即停止。'
        Start-Sleep -Seconds 2
        exit 0
    } catch {
        Write-Host "`r[潜忆] 等待中… $tries/$maxTries" -NoNewline
    }
} while ($tries -lt $maxTries)

Write-Host "`n[潜忆] 启动超时。请查看最小化的 uvicorn 窗口里的报错信息。" -ForegroundColor Red
exit 1
