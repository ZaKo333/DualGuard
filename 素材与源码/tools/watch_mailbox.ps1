# Mailbox watcher: print appended lines whenever the shared letter file grows.
# ASCII-only output: Windows PowerShell 5.1 reads BOM-less UTF-8 as GBK and would mangle CJK.
param(
    [int]$Minutes = 60,
    [int]$IntervalSec = 20
)

# 2026-12-09: 由脚本位置推根目录（本文件在 <根>\素材与源码\tools），目录改名后不用改这一行
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$box = Join-Path $root "_对话与产物\信箱\00-信箱-与隔壁-全文-20261129.md"

$lastLen = 0
$lastLines = 0
if (Test-Path $box) {
    $lastLen = (Get-Item $box).Length
    $lastLines = ([System.IO.File]::ReadAllLines($box)).Count
}
Write-Output "[watch] start: $lastLines lines, poll ${IntervalSec}s for ${Minutes} min"

$deadline = (Get-Date).AddMinutes($Minutes)
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Seconds $IntervalSec
    if (-not (Test-Path $box)) { continue }
    $len = (Get-Item $box).Length
    if ($len -eq $lastLen) { continue }

    Start-Sleep -Milliseconds 600
    $lines = [System.IO.File]::ReadAllLines($box)
    $now = [datetime]::Now.ToString("HH:mm:ss")
    Write-Output ""
    Write-Output "=== CHANGE $now : $lastLines -> $($lines.Count) lines ==="
    if ($lines.Count -gt $lastLines) {
        $start = [Math]::Max(0, $lastLines - 2)
        for ($i = $start; $i -lt $lines.Count; $i++) { Write-Output $lines[$i] }
    } else {
        Write-Output "(line count did not grow; file may have been rewritten)"
    }
    $lastLen = $len
    $lastLines = $lines.Count
}
Write-Output ""
Write-Output "[watch] done at $lastLines lines"
