@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 潜忆 Dive into Memory

echo.
echo  ============================================
echo    潜忆 Dive into Memory
echo  ============================================
echo.

REM ---------- 1. 虚拟环境 ----------
if exist ".venv\Scripts\python.exe" goto :start

echo [1/3] 首次运行，正在创建运行环境...

set "PYCMD="
where py >nul 2>nul && set "PYCMD=py -3"
if not defined PYCMD (
  where python >nul 2>nul && set "PYCMD=python"
)
if not defined PYCMD (
  echo.
  echo  [错误] 没有找到 Python。
  echo         请先安装 Python 3.10 或更高版本： https://www.python.org/downloads/
  echo         安装时务必勾选 "Add Python to PATH"。
  echo.
  pause
  exit /b 1
)

%PYCMD% -m venv ".venv"
if errorlevel 1 (
  echo.
  echo  [错误] 创建虚拟环境失败。请确认 Python 版本为 3.10 以上，
  echo         且当前目录路径不含特殊字符。
  echo.
  pause
  exit /b 1
)

echo [2/3] 正在安装依赖，首次约需 3-10 分钟...
".venv\Scripts\python.exe" -m pip install --upgrade pip -q -i https://pypi.tuna.tsinghua.edu.cn/simple

REM 先装 CPU 版 torch，避免拉取 2GB 以上的显卡版本
".venv\Scripts\python.exe" -m pip install torch --index-url https://download.pytorch.org/whl/cpu -q
if errorlevel 1 (
  echo        CPU 版 PyTorch 安装失败，改用默认源重试...
  ".venv\Scripts\python.exe" -m pip install torch -q -i https://pypi.tuna.tsinghua.edu.cn/simple
)

".venv\Scripts\python.exe" -m pip install -r requirements.txt -q -i https://pypi.tuna.tsinghua.edu.cn/simple
if errorlevel 1 (
  echo.
  echo  [错误] 依赖安装失败，请检查网络后重新运行本文件。
  echo.
  pause
  exit /b 1
)

echo       环境就绪。

:start
REM ---------- 2. 启动 ----------
echo [3/3] 正在启动，首次需要下载语义模型（约 718MB），请耐心等待...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0_start.ps1"
if errorlevel 1 (
  echo.
  echo  启动失败。若为首次运行，请确认网络可访问 hf-mirror.com 以下载语义模型。
  echo.
  pause
)
exit /b 0
