# Build ShenYingServer (FastAPI backend + web frontend) into an onedir exe.
# Usage (from 素材与源码, shenying env):
#   pwsh -File packaging\build_server.ps1
# Add -WithGeneratedModel to also copy the 1.16GB generated-face model + head npz
# next to the exe (external runtime asset, optional; missing -> axis degrades to
# not_supported per contract).
param(
    [switch]$WithGeneratedModel
)

$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $PSScriptRoot   # packaging/ -> 素材与源码
$Proj = Split-Path -Parent $Root           # project root

$Py = Join-Path $env:USERPROFILE ".conda\envs\shenying\python.exe"
if (-not (Test-Path $Py)) {
    $Py = (Get-Command python -ErrorAction Stop).Source
}

Push-Location $Root
try {
    Write-Host "== PyInstaller build (takes a few minutes) ==" -ForegroundColor Cyan
    & $Py -m PyInstaller packaging\server.spec --noconfirm 2>&1 | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed: exit=$LASTEXITCODE" }

    $Dist = Join-Path $Root "dist\ShenYingServer"

    # Editable config lives next to the exe so token/backend can change without rebuild.
    New-Item -ItemType Directory -Force -Path (Join-Path $Dist "configs") | Out-Null
    Copy-Item (Join-Path $Root "configs\server.yaml")  (Join-Path $Dist "configs\server.yaml")  -Force
    Copy-Item (Join-Path $Root "configs\backend.bat")  (Join-Path $Dist "configs\backend.bat")  -Force
    Copy-Item (Join-Path $Root "configs\backend.json") (Join-Path $Dist "configs\backend.json") -Force
    Copy-Item (Join-Path $Root "secrets.sample.bat")   (Join-Path $Dist "secrets.sample.bat")   -Force
    if (Test-Path (Join-Path $Root "secrets.bat")) {
        Copy-Item (Join-Path $Root "secrets.bat") (Join-Path $Dist "secrets.bat") -Force
        Write-Host "[note] secrets.bat copied (contains token/key) - replace before release" -ForegroundColor Yellow
    } else {
        Write-Host "[note] secrets.bat not found; exe starts with dev-token empty key (联调 only)" -ForegroundColor Yellow
    }

    if ($WithGeneratedModel) {
        New-Item -ItemType Directory -Force -Path (Join-Path $Dist "_对话与产物\模型") | Out-Null
        New-Item -ItemType Directory -Force -Path (Join-Path $Dist "鉴真基线测试\结果\验收") | Out-Null
        Copy-Item (Join-Path $Proj "_对话与产物\模型\gend_feat.onnx") `
            (Join-Path $Dist "_对话与产物\模型\gend_feat.onnx") -Force
        Copy-Item (Join-Path $Proj "鉴真基线测试\结果\验收\face_gen_head.npz") `
            (Join-Path $Dist "鉴真基线测试\结果\验收\face_gen_head.npz") -Force
        Write-Host "[OK] generated-face model (1.16GB) bundled next to exe" -ForegroundColor Green
    }

    Write-Host ""
    Write-Host "[done] output: $Dist\ShenYingServer.exe" -ForegroundColor Green
    Write-Host "       double-click exe, then open http://127.0.0.1:8000/ (web panel same-origin)" -ForegroundColor Green
    if (-not $WithGeneratedModel) {
        Write-Host "       generated-face axis needs the 1.16GB model; rerun with -WithGeneratedModel" -ForegroundColor Yellow
    }
}
finally {
    Pop-Location
}
