# DualGuard 桌面版构建脚本
# 用法：powershell -ExecutionPolicy Bypass -File build_tools\build_exe.ps1

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $PSScriptRoot
$py = Join-Path $here ".venv\Scripts\python.exe"

if (-not (Test-Path $py)) {
    Write-Error "未找到 .venv 虚拟环境：$py"
}

Push-Location $here
try {
    & $py -m PyInstaller --noconfirm --clean `
        --distpath (Join-Path $here "dist") `
        --workpath (Join-Path $here "build") `
        (Join-Path $here "build_tools\DualGuard.spec")

    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller 打包失败，退出码 $LASTEXITCODE"
    }

    $exe = Join-Path $here "dist\DualGuard.exe"
    if (-not (Test-Path $exe)) {
        throw "没有生成 $exe"
    }

    Copy-Item -LiteralPath $exe -Destination (Join-Path $here "DualGuard.exe") -Force
    $size = [math]::Round((Get-Item $exe).Length / 1MB, 1)
    Write-Host "完成：DualGuard.exe（$size MB）"
}
finally {
    Pop-Location
}
