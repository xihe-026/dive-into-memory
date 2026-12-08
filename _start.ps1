# 潜忆 Dive into Memory —— 启动脚本
# 负责：挑选解释器 → 建虚拟环境 → 装依赖 → 下载语义模型 → 起服务 → 打开浏览器

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
Set-Location $root

$venvDir = Join-Path $root '.venv'
$venvPy = Join-Path $venvDir 'Scripts\python.exe'
$mirror = 'https://pypi.tuna.tsinghua.edu.cn/simple'
$port = 8010
$baseUrl = "http://127.0.0.1:$port"

function Say($text, $color = 'Gray') {
    Write-Host $text -ForegroundColor $color
}

Say ''
Say '  ============================================' Cyan
Say '    潜忆 Dive into Memory' Cyan
Say '  ============================================' Cyan
Say ''

# ---------- 1. 运行环境 ----------
$readyFlag = Join-Path $venvDir '.ready'
if (-not (Test-Path $venvPy)) {
    Say ' [1/4] 首次运行，正在挑选 Python 解释器...' Cyan

    $candidates = @(
        @{ Exe = 'py'; Argv = @('-3.12') },
        @{ Exe = 'py'; Argv = @('-3.13') },
        @{ Exe = 'py'; Argv = @('-3.11') },
        @{ Exe = 'py'; Argv = @('-3.10') },
        @{ Exe = 'python'; Argv = @() }
    )
    $check = @('-c', 'import sys; v=sys.version_info; sys.exit(0 if v[0]==3 and v[1] in (10,11,12,13) else 1)')
    $chosen = $null
    foreach ($c in $candidates) {
        if (-not (Get-Command $c.Exe -ErrorAction SilentlyContinue)) { continue }
        $ErrorActionPreference = 'Continue'
        $argv = $c.Argv + $check
        & $c.Exe @argv 2>$null | Out-Null
        $code = $LASTEXITCODE
        $ErrorActionPreference = 'Stop'
        if ($code -eq 0) { $chosen = $c; break }
    }

    if (-not $chosen) {
        Say ' [错误] 没有找到可用的 Python。' Red
        Say ''
        Say '        这个项目需要 Python 3.10 - 3.13（推荐 3.12）。'
        Say '        PyTorch 目前还没有适配 3.14 及以上版本的安装包。'
        Say ''
        Say '        请到这里下载 3.12.x： https://www.python.org/downloads/'
        Say '        安装时勾选 "Add Python to PATH"，装完重新运行本文件。'
        Say ''
        if (Test-Path $venvDir) {
            Say '        另外：目录里已有一个不可用的 .venv，换好 3.12 之后先把它删掉。'
            Say ''
        }
        Read-Host '按回车退出'
        exit 1
    }

    $argv = $chosen.Argv + @('-m', 'venv', $venvDir)
    & $chosen.Exe @argv
    if ($LASTEXITCODE -ne 0) {
        Say ' [错误] 创建虚拟环境失败。请确认当前目录路径不含特殊字符。' Red
        Read-Host '按回车退出'
        exit 1
    }

    Say '       解释器就绪。' Green
}

# 依赖与虚拟环境分开判断：安装被中断后重新运行，会从这里补装
if (-not (Test-Path $readyFlag)) {
    Say ' [2/4] 正在安装依赖，首次约需 5-15 分钟...' Cyan
    & $venvPy -m pip install --upgrade pip -q -i $mirror

    # 只装 CPU 版 PyTorch，省掉 2GB 以上的显卡包
    & $venvPy -m pip install torch --index-url https://download.pytorch.org/whl/cpu --timeout 120
    if ($LASTEXITCODE -ne 0) {
        Say '       下载被中断，重试一次...' Yellow
        & $venvPy -m pip install torch --index-url https://download.pytorch.org/whl/cpu --timeout 180
    }
    if ($LASTEXITCODE -ne 0) {
        Say ' [错误] PyTorch 安装失败，请检查网络后重新运行。' Red
        Read-Host '按回车退出'
        exit 1
    }

    & $venvPy -m pip install -r (Join-Path $root 'requirements.txt') -q -i $mirror
    if ($LASTEXITCODE -ne 0) {
        Say '       镜像源不通，改用官方 PyPI 重试...' Yellow
        & $venvPy -m pip install -r (Join-Path $root 'requirements.txt') -q
    }
    if ($LASTEXITCODE -ne 0) {
        Say ' [错误] 依赖安装失败，请检查网络后重新运行。' Red
        Read-Host '按回车退出'
        exit 1
    }

    New-Item -ItemType File -Path $readyFlag -Force | Out-Null
    Say '       环境就绪。' Green
}

# ---------- 2. 已经在跑？ ----------
try {
    $null = Invoke-WebRequest -Uri "$baseUrl/api/library" -UseBasicParsing -TimeoutSec 2
    Say ' [潜忆] 服务已在运行，直接打开浏览器...' Cyan
    Start-Process $baseUrl
    exit 0
} catch {}

# ---------- 3. 语义模型 ----------
$modelBin = Join-Path $root 'models\chinese-clip-vit-base-patch16\pytorch_model.bin'
$needModel = (-not (Test-Path $modelBin)) -or ((Get-Item $modelBin).Length -lt 100MB)
if ($needModel) {
    Say ' [3/4] 首次运行：正在下载中文语义模型（约 718MB）...' Yellow
    Say '       走国内镜像，不通时会自动换官方源；都不需要代理。'
    & $venvPy -m pip install -q huggingface_hub -i $mirror
    & $venvPy (Join-Path $root 'download_model.py')
    if ($LASTEXITCODE -ne 0) {
        Say ' [错误] 模型下载失败。' Red
        Say '        可手动重试：.venv\Scripts\python.exe download_model.py'
        Read-Host '按回车退出'
        exit 1
    }
}

# ---------- 4. 起服务 ----------
Say ' [4/4] 正在唤醒深海...首次启动要加载语义模型，请稍候。' Cyan
Say '       冷启动约 30-90 秒，之后每次打开都很快。'

$proc = Start-Process -FilePath $venvPy `
    -ArgumentList @('-m', 'uvicorn', 'app:app', '--host', '127.0.0.1', '--port', $port) `
    -WorkingDirectory $root `
    -WindowStyle Minimized `
    -PassThru

Say "       uvicorn PID = $($proc.Id)"

$tries = 0
$maxTries = 90
do {
    $tries++
    Start-Sleep -Seconds 3
    try {
        $null = Invoke-WebRequest -Uri "$baseUrl/api/library" -UseBasicParsing -TimeoutSec 2
        Say ''
        Say " [潜忆] 已就绪（$($tries * 3) 秒），正在打开浏览器..." Green
        Start-Process $baseUrl
        Say '        服务运行在一个最小化的窗口里，关掉那个窗口即停止。'
        Start-Sleep -Seconds 2
        exit 0
    } catch {
        Write-Host "`r       [潜忆] 等待中... $tries/$maxTries" -NoNewline
    }
} while ($tries -lt $maxTries)

Say ''
Say ' [错误] 启动超时。请查看最小化的 uvicorn 窗口里的报错信息。' Red
Read-Host '按回车退出'
exit 1
