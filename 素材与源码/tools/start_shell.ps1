# start_shell.ps1 - 起 / 复用 Electron 桌面壳（2026-12-09 20:10 by 2号）
#
# 为什么单独写这个脚本：直接敲 `electron.exe .` 有概率"闪一下就没了"——
# 宿主环境里带着 ELECTRON_RUN_AS_NODE=1，Electron 会以纯 Node 模式启动，
# main.js 第 7 行 app.commandLine 直接是 undefined：
#     TypeError: Cannot read properties of undefined (reading 'commandLine')
# 没有窗口、没有退出码，看起来像没反应。launch_all.py 里早已 pop 掉这个变量，
# 所以双击 DualGuard.exe 起壳从不出错，只有手工起的人会踩。
#
# 用法：
#   .\start_shell.ps1                  # 起一个（已有就聚焦，不重复起）
#   .\start_shell.ps1 -Api http://127.0.0.1:8019
#   .\start_shell.ps1 -Wait            # 前台等它退出（Ctrl+C 结束）
param(
    [string]$Api = "http://127.0.0.1:8000",
    [switch]$Wait
)

$ErrorActionPreference = "Stop"

$Root  = Split-Path -Parent $PSScriptRoot                    # 素材与源码
$Proj  = Split-Path -Parent $Root                        # 项目根（前端整合V3 在这里，不在 素材与源码 下）
$Shell = Join-Path $Proj "前端整合V3\ui-shell"
$Exe   = Join-Path $Shell "node_modules\electron\dist\electron.exe"

if (-not (Test-Path $Exe)) {
    Write-Host "[FAIL] Electron 不在：$Exe" -ForegroundColor Red
    Write-Host "       先在 ui-shell 里 npm install" -ForegroundColor DarkGray
    exit 1
}
if (-not (Test-Path (Join-Path $Shell "web\index.html"))) {
    Write-Host "[WARN] ui-shell\web\index.html 不存在，页面会白屏" -ForegroundColor Yellow
    Write-Host "       先跑：node $Root\前端整合V3\ui-shell\tools\copy-web.js" -ForegroundColor DarkGray
}

# 已经在跑就只聚焦，不在进程里再叠一个（同名窗口无法区分，会点错）
$running = @(Get-Process electron -ErrorAction SilentlyContinue)
if ($running.Count -gt 0) {
    Write-Host "[OK] 已有 Electron 壳在跑（pid $(($running | ForEach-Object { $_.Id }) -join ',')），只聚焦不新起" -ForegroundColor Yellow
    $ws = New-Object -ComObject WScript.Shell
    foreach ($w in ($running | Where-Object { $_.MainWindowTitle })) {
        $null = $ws.AppActivate($w.Id)
        Write-Host "     聚焦窗口：$($w.MainWindowTitle)" -ForegroundColor DarkGray
    }
    exit 0
}

# 关键一行：清掉"把自己当 node"的继承变量
Remove-Item Env:ELECTRON_RUN_AS_NODE -ErrorAction SilentlyContinue
$env:SHENYING_API = $Api

Write-Host "[..] 起壳：$Exe ." -ForegroundColor Cyan
Write-Host "     cwd  $Shell" -ForegroundColor DarkGray
Write-Host "     API  $Api" -ForegroundColor DarkGray

if ($Wait) {
    Push-Location $Shell
    try { & $Exe . } finally { Pop-Location }
} else {
    $p = Start-Process -FilePath $Exe -ArgumentList "." -WorkingDirectory $Shell -PassThru
    Start-Sleep -Milliseconds 1500
    if ($p.HasExited) {
        Write-Host "[FAIL] 壳起完立刻退出（exit=$($p.ExitCode)），看上面有没有 commandLine 报错" -ForegroundColor Red
        exit 1
    }
    Write-Host "[OK] 壳已起，pid $($p.Id)" -ForegroundColor Green
}