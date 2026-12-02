# 体积看板：按"可再生 / 不可再生"给目录分档，并给出可回收体积估算。
# 用法：在项目根目录执行
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\du_report.ps1
# 只读，不删任何文件。

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root

function Get-SizeMB([string]$path) {
    if (-not (Test-Path $path)) { return 0 }
    $sum = (Get-ChildItem $path -Recurse -File -ErrorAction SilentlyContinue |
            Measure-Object Length -Sum).Sum
    if (-not $sum) { return 0 }
    return [math]::Round($sum / 1MB, 1)
}

# 三档：keep=不可再生或正在用；regen=能一条命令重建；ext=交付件（可挪到外部盘）
$tiers = [ordered]@{
    "keep  鉴真模型（v2.0）"        = @{ path = "鉴真模型";                 tier = "keep";  note = "A/B 对照还要用" }
    "keep  鉴真模型2（v2.1）"       = @{ path = "鉴真模型2";                tier = "keep";  note = "当前档案 v21 正在跑" }
    "keep  视频\AI视频（247 条假样本）" = @{ path = "鉴真基线测试\视频\AI视频"; tier = "keep";  note = "标定/训练唯一假样本" }
    "keep  素材与源码\dist"          = @{ path = "素材与源码\dist";          tier = "regen"; note = "exe 目录，重建约 40 秒" }
    "regen 素材与源码\build"         = @{ path = "素材与源码\build";         tier = "regen"; note = "打包中间物，平时不存在" }
    "regen _对话与产物\wheels-torch"   = @{ path = "_对话与产物\wheels-torch-cu128"; tier = "regen"; note = "torch 已装好，重装可再下" }
    "regen _对话与产物\out-*"          = @{ path = "_对话与产物\out-20261201";   tier = "regen"; note = "历史截图与日志" }
    "ext   release\*suite.7z*"      = @{ path = "release";                 tier = "ext";   note = "两套模型的压缩备份（与上面重复）" }
}

Write-Host "`n=== 分档体积 ===" -ForegroundColor Cyan
$keepMb = 0; $regenMb = 0; $extMb = 0
foreach ($k in $tiers.Keys) {
    $t = $tiers[$k]
    $mb = Get-SizeMB $t.path
    switch ($t.tier) {
        "keep"  { $keepMb  += $mb }
        "regen" { $regenMb += $mb }
        "ext"   { $extMb   += $mb }
    }
    "{0,-34} {1,9:N1} MB  [{2}] {3}" -f $k, $mb, $t.tier, $t.note
}

Write-Host "`n=== 视频明细 ===" -ForegroundColor Cyan
foreach ($d in (Get-ChildItem "鉴真基线测试\视频" -Directory -ErrorAction SilentlyContinue)) {
    "{0,-10} {1,9:N1} MB  {2,4} 文件" -f $d.Name, (Get-SizeMB $d.FullName),
        (Get-ChildItem $d.FullName -Recurse -File).Count
}

$totalMb = Get-SizeMB "."
$freeGb = [math]::Round((Get-PSDrive D).Free / 1GB, 1)
Write-Host "`n=== 合计 ===" -ForegroundColor Cyan
"项目总计        {0,9:N1} MB  ({1:N2} GB)" -f $totalMb, ($totalMb / 1024)
"D 盘剩余        {0,9:N1} GB" -f $freeGb
"可回收（regen）  {0,9:N1} MB" -f $regenMb
"可外置（ext）    {0,9:N1} MB" -f $extMb
"整理后约        {0,9:N1} MB  ({1:N2} GB)" -f ($totalMb - $regenMb - $extMb), (($totalMb - $regenMb - $extMb) / 1024)
Write-Host "`n提示：release\*suite.7z* 是 鉴真模型 + 鉴真模型2 的压缩备份，" -ForegroundColor Yellow
Write-Host "      本地两份解压目录都在，需要发布时用 tools\make_release.ps1 重新打包即可。" -ForegroundColor Yellow
