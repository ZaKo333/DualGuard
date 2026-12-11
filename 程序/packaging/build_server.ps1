# Build ShenYingServer (FastAPI backend + web frontend) into an onedir exe.
# Usage (from 程序, shenying env):
#   pwsh -File packaging\build_server.ps1
# Add -WithGeneratedModel to also copy the 1.16GB generated-face model + head npz
# next to the exe (external runtime asset, optional; missing -> axis degrades to
# not_supported per contract).
param(
    [switch]$WithGeneratedModel
)

$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $PSScriptRoot   # packaging/ -> 程序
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
# 2026-12-09 20:45 (2hao): scam rule libraries are DATA files read by scam_rules.py /
# scam_semantic.py. They used to be missing from the package, which made the rule layer
# silently degrade to 0 rules (no log at all). Ship them next to the exe and guard them below.
Copy-Item (Join-Path $Root "configs\scam_rules.yaml")    (Join-Path $Dist "configs\scam_rules.yaml")    -Force
Copy-Item (Join-Path $Root "configs\scam_semantic.yaml") (Join-Path $Dist "configs\scam_semantic.yaml") -Force
    Copy-Item (Join-Path $Root "secrets.sample.bat")   (Join-Path $Dist "secrets.sample.bat")   -Force
    if (Test-Path (Join-Path $Root "secrets.bat")) {
        Copy-Item (Join-Path $Root "secrets.bat") (Join-Path $Dist "secrets.bat") -Force
        Write-Host "[note] secrets.bat copied (contains token/key) - replace before release" -ForegroundColor Yellow
    } else {
        Write-Host "[note] secrets.bat not found; exe starts with dev-token empty key (联调 only)" -ForegroundColor Yellow
    }

    if ($WithGeneratedModel) {
        # 2026-12-11（2号 P3-2）：落点从 模型资源\ 改成 models\face\，
        # 对齐 generated_scorer 的 exe 旁候选（exe_dir/models/face），
        # 发行包里只留这一份 1.16GB，不再 程序\models 与 dist 各带一份。
        New-Item -ItemType Directory -Force -Path (Join-Path $Dist "models\face") | Out-Null
        New-Item -ItemType Directory -Force -Path (Join-Path $Dist "鉴真基线测试\结果\验收") | Out-Null
        Copy-Item (Join-Path $Proj "模型资源\gend_feat.onnx") `
            (Join-Path $Dist "models\face\gend_feat.onnx") -Force
        Copy-Item (Join-Path $Proj "鉴真基线测试\结果\验收\face_gen_head.npz") `
            (Join-Path $Dist "鉴真基线测试\结果\验收\face_gen_head.npz") -Force
        Write-Host "[OK] generated-face model (1.16GB) bundled next to exe" -ForegroundColor Green
    }

    # ---------------------------------------------------------------- build guard
    # 2026-12-09 20:06 (2hao): PyInstaller --noconfirm DELETES the whole dist\ShenYingServer\
    # tree, so every build must re-copy the editable configs. If a copy is skipped the exe
    # silently runs with built-in defaults (enter_p 0.8, audio_ai_threshold 0.98) and the
    # UI shows nothing wrong -- that is exactly the "green but wrong" failure we hit twice
    # tonight. So: verify the copies byte-for-byte and stamp the build with its git HEAD.
    $checks = @(
        "configs\server.yaml",
        "configs\backend.bat",
        "configs\backend.json",
        "configs\scam_rules.yaml",
        "configs\scam_semantic.yaml",
        "secrets.sample.bat"
    )
    foreach ($rel in $checks) {
        $srcPath = Join-Path $Root $rel
        $dstPath = Join-Path $Dist $rel
        if (-not (Test-Path $dstPath)) { throw "config missing after build: $rel" }
        $a = (Get-FileHash $srcPath -Algorithm SHA256).Hash
        $b = (Get-FileHash $dstPath -Algorithm SHA256).Hash
        if ($a -ne $b) { throw "config mismatch after build: $rel ($($a.Substring(0,8)) vs $($b.Substring(0,8)))" }
        Write-Host ("[OK] {0} sha={1}" -f $rel, $a.Substring(0, 12)) -ForegroundColor DarkGray
    }

    $head = "unknown"
    try { $head = (& git -C $Proj rev-parse --short HEAD 2>$null) } catch { }
    $dirty = ""
    try {
        $st = & git -C $Proj status --porcelain -- server configs packaging 2>$null
        if ($st) { $dirty = "DIRTY(server/configs/packaging)" }
    } catch { }
    $info = @(
        "build_time = $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')",
        "git_head   = $head $dirty",
        "exe        = ShenYingServer.exe",
        "server.yaml sha256_12 = $((Get-FileHash (Join-Path $Dist 'configs\server.yaml') -Algorithm SHA256).Hash.Substring(0,12))",
        "",
        "compare build_time against the mtimes of:",
        "  server\api\main.py  server\core\session.py  server\core\pet_listener.py",
        "if any source file is NEWER than build_time, this exe is stale -- rebuild."
    ) -join "`r`n"
    Set-Content -Path (Join-Path $Dist "BUILD_INFO.txt") -Value $info -Encoding UTF8
    Write-Host "[OK] BUILD_INFO.txt written (git $head $dirty)" -ForegroundColor Green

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
