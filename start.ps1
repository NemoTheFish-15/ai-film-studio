# 一键启动演示（Windows PowerShell）
# 用法：右键此文件 -> 使用 PowerShell 运行；或在终端执行 .\start.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

$py = Join-Path $root ".venv\Scripts\python.exe"

if (-not (Test-Path $py)) {
    Write-Host "[1/3] 首次运行，创建虚拟环境..." -ForegroundColor Cyan
    py -3.14 -m venv .venv
    Write-Host "[2/3] 安装依赖（fastapi / uvicorn）..." -ForegroundColor Cyan
    & $py -m pip install -q --disable-pip-version-check -r requirements.txt `
        -i https://pypi.tuna.tsinghua.edu.cn/simple
}

Write-Host ""
Write-Host "  演示地址： http://127.0.0.1:8077" -ForegroundColor Green
Write-Host "  停止服务： 在此窗口按 Ctrl+C" -ForegroundColor DarkGray
Write-Host ""

& $py scripts\run_web.py
