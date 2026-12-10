# 重启 8000（追加日志，不冲掉历史）
#
# 为什么要有这个脚本：
#   1. `Start-Process -RedirectStandardOutput` 每次都是**覆盖**写。2026-12-09 17:20
#      我用它重启，把 `out\src_server.log` 里 3号 正在分析的 1000+ 行 `[generated]`
#      冲没了。这里统一用 cmd 的 `>>` 追加，并在重启处打一行分隔标记。
#   2. 走 cmd 时 `set PYTHONUTF8=1 && ...` 会把值设成 `"1 "`（尾随空格），Python 直接
#      `Fatal Python error: preconfig_init_utf8_mode`，端口会空着。必须用 `set "VAR=1"`。
#   3. python 带 `-u`：日志走 `>>` 时 stdout 是块缓冲，现场看日志会延迟。
#
# 用法：
#   powershell -ExecutionPolicy Bypass -File tools\restart_server.ps1
#   powershell -ExecutionPolicy Bypass -File tools\restart_server.ps1 -Port 8000 -Wait 20

param(
    [int]$Port = 8000,
    [int]$Wait = 20,
    [string]$Bind = "127.0.0.1"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$py = "C:\Users\ZAKO3333\.conda\envs\shenying\python.exe"
$log = Join-Path $root "out\src_server.log"
$err = Join-Path $root "out\src_server.err.log"

if (-not (Test-Path $py)) { throw "python 不在：$py" }

$listeners = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
foreach ($c in $listeners) {
    $p = Get-Process -Id $c.OwningProcess -ErrorAction SilentlyContinue
    if ($p) {
        Write-Host ("[restart] 停掉旧进程 pid={0} {1}" -f $p.Id, $p.ProcessName)
        Stop-Process -Id $p.Id -Force
    }
}
Start-Sleep -Seconds 2

$stamp = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
$mark = "===== restart $stamp port=$Port ====="

$cmdTemplate = @'
cd /d "{0}" && set "PYTHONIOENCODING=utf-8" && set "PYTHONUTF8=1" && echo {1} >> "{2}" && "{3}" -u -m uvicorn server.api.main:app --host {4} --port {5} --log-level warning >> "{2}" 2>> "{6}"
'@
$cmd = $cmdTemplate.Trim() -f $root, $mark, $log, $py, $Bind, $Port, $err

$proc = Start-Process -FilePath "cmd.exe" -ArgumentList @("/c", $cmd) -WorkingDirectory $root -WindowStyle Hidden -PassThru
Write-Host ("[restart] 拉起 cmd pid={0}（日志追加到 {1}）" -f $proc.Id, $log)

for ($i = 0; $i -lt $Wait; $i++) {
    Start-Sleep -Seconds 1
    $l = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    if ($l) {
        $ownerPid = ($l | Select-Object -First 1).OwningProcess
        Write-Host ("[restart] 端口 {0} 已监听，owner pid={1}（{2}s）" -f $Port, $ownerPid, ($i + 1))
        try {
            $h = Invoke-RestMethod -Uri ("http://{0}:{1}/healthz" -f $Bind, $Port) -TimeoutSec 20
            Write-Host ("[restart] /healthz ok={0} generated={1}" -f $h.ok, $h.generated_available)
        } catch {
            Write-Warning ("[restart] /healthz 还没起来：{0}" -f $_.Exception.Message)
        }
        exit 0
    }
}
Write-Warning "[restart] $Wait 秒内没监听上，去看 out\src_server.err.log"
exit 1
