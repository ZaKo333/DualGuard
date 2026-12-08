<#
.SYNOPSIS
    一键打包 GitHub Release 附件：上游模型套件 + 客户端 exe，按 1900MB 切分卷。

.DESCRIPTION
    产出的东西全部落在 -OutDir（默认 <仓库>/release），可以直接拖到 GitHub Release 页面上传。

    两个资产：
      DualGuard-suite.7z.001 / .002 …          上游套件目录（鉴真模型/ 和/或 鉴真模型2/，存在哪个打哪个）
      DualGuard-client-exe.zip                 素材与源码/dist（约 191MB，单卷）

    另有 install_from_release.ps1、SHA256SUMS.txt、MANIFEST.json、使用说明.md 一起放进去。

    有 7-Zip 时用 `7z a -v1900m` 出 .7z.001 分卷；没有就退回 .NET 原生 zip + 按字节切分的 .001。
    两条路都能被 install_from_release.ps1 解开，团队成员不需要装 7-Zip。

.PARAMETER OutDir
    输出目录，默认 <仓库>/release。

.PARAMETER VolumeMB
    单卷大小（MB），默认 1900。GitHub Release 单文件上限 2GiB=2048MB，留 148MB 余量。

.PARAMETER SkipSuite
    跳过 4.7GB 的模型套件，只打 exe（验证脚本本身时用这个，几十秒）。

.PARAMETER SkipExe
    跳过客户端 exe。

.PARAMETER Force
    输出目录已有同名文件就覆盖。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File tools\make_release.ps1 -SkipSuite
    只打 exe，快速验证打包链路。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File tools\make_release.ps1
    完整打包（约 4.9GB，2~5 分钟，视磁盘而定）。
#>
[CmdletBinding()]
param(
    [string]$OutDir = "",
    [int]$VolumeMB = 1900,
    [ValidateSet('auto', '7z', 'zip')][string]$Format = 'auto',
    [switch]$SkipSuite,
    [switch]$SkipExe,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.IO.Compression | Out-Null
Add-Type -AssemblyName System.IO.Compression.FileSystem | Out-Null

$Root = Split-Path $PSScriptRoot -Parent
if (-not $OutDir) { $OutDir = Join-Path $Root 'release' }
$OutDir = [System.IO.Path]::GetFullPath($OutDir)
$ChunkSize = [long]$VolumeMB * 1MB
$Suites = @('鉴真模型', '鉴真模型2') | ForEach-Object { Join-Path $Root $_ }
$Dist = Join-Path $Root '素材与源码\dist'

function Say([string]$Msg, [string]$Kind = 'info') {
    switch ($Kind) {
        'step' { Write-Host "`n== $Msg" -ForegroundColor Cyan }
        'ok'   { Write-Host "   [OK]   $Msg" -ForegroundColor Green }
        'warn' { Write-Host "   [WARN] $Msg" -ForegroundColor Yellow }
        'err'  { Write-Host "   [ERR]  $Msg" -ForegroundColor Red }
        default { Write-Host "   $Msg" }
    }
}

function Get-Sha256([string]$Path) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    $fs = [System.IO.File]::OpenRead($Path)
    try { $hash = $sha.ComputeHash($fs) } finally { $fs.Dispose(); $sha.Dispose() }
    return ([System.BitConverter]::ToString($hash) -replace '-', '').ToLowerInvariant()
}

function Test-FreeSpace([string]$Dir, [long]$NeedBytes, [string]$Why) {
    $drive = New-Object System.IO.DriveInfo ([System.IO.Path]::GetPathRoot($Dir))
    $free = $drive.AvailableFreeSpace
    if ($free -lt $NeedBytes) {
        $gb = [math]::Round($NeedBytes / 1GB, 1)
        $fg = [math]::Round($free / 1GB, 1)
        throw "磁盘空间不够：$Why 需要约 ${gb}GB，$($drive.Name) 只剩 ${fg}GB"
    }
    Say ("磁盘余量 {0:N1}GB，本次需要约 {1:N1}GB（{2}）" -f ($free / 1GB), ($NeedBytes / 1GB), $Why)
}

# 把一堆目录打成 zip，保留 <目录名>/<相对路径> 结构。用 NoCompression：
# onnx 权重压缩率极低，Deflate 要跑好几分钟换不来 5%；Store 是纯拷贝，快一个量级。
function New-StoredZip {
    param([string[]]$Sources, [string]$ZipPath, [switch]$NoBasePrefix,
        [System.IO.Compression.CompressionLevel]$Level = [System.IO.Compression.CompressionLevel]::NoCompression)

    $fs = [System.IO.File]::Create($ZipPath)
    $zip = New-Object System.IO.Compression.ZipArchive(
        $fs, [System.IO.Compression.ZipArchiveMode]::Create, $true)
    $count = 0
    try {
        foreach ($src in $Sources) {
            $baseDir = $src.TrimEnd('\')
            $baseName = Split-Path $baseDir -Leaf
            $files = Get-ChildItem -LiteralPath $baseDir -Recurse -File -Force
            foreach ($f in $files) {
                $rel = $f.FullName.Substring($baseDir.Length + 1).Replace('\', '/')
                $entryName = if ($NoBasePrefix) { $rel } else { "$baseName/$rel" }
                $entry = $zip.CreateEntry($entryName, $Level)
                $in = $f.OpenRead()
                $out = $entry.Open()
                try { $in.CopyTo($out, 1MB) } finally { $out.Dispose(); $in.Dispose() }
                $count++
                if ($count % 200 -eq 0) { Write-Host "`r   ... $count 个文件" -NoNewline }
            }
        }
    } finally {
        $zip.Dispose()
        $fs.Dispose()
    }
    Write-Host "`r   ... $count 个文件"
}

# 按字节切分，产出 name.001 / name.002 ...
function Split-File {
    param([string]$Path, [string]$Base, [long]$Chunk)

    $parts = New-Object System.Collections.Generic.List[string]
    $in = [System.IO.File]::OpenRead($Path)
    $buf = New-Object byte[] (4MB)
    $idx = 1
    $out = $null
    $written = [long]0
    try {
        while ($true) {
            if ($null -eq $out) {
                $name = '{0}.{1:D3}' -f $Base, $idx
                $out = [System.IO.File]::Create($name)
                $parts.Add($name)
                $idx++
                $written = [long]0
            }
            $room = $Chunk - $written
            $want = [int][Math]::Min([long]$buf.Length, $room)
            $n = $in.Read($buf, 0, $want)
            if ($n -le 0) { break }
            $out.Write($buf, 0, $n)
            $written += $n
            if ($written -ge $Chunk) { $out.Dispose(); $out = $null }
        }
    } finally {
        if ($out) { $out.Dispose() }
        $in.Dispose()
    }
    return $parts
}

function Find-7z {
    # 1) 注册表：7-Zip 装在哪都记在这儿，别只认 Program Files（本机就在 E:\WORK\工具\zip\7-Zip\）
    foreach ($key in @('HKLM:\SOFTWARE\7-Zip', 'HKLM:\SOFTWARE\WOW6432Node\7-Zip', 'HKCU:\SOFTWARE\7-Zip')) {
        if (Test-Path $key) {
            $p = (Get-ItemProperty -Path $key -ErrorAction SilentlyContinue).Path
            if ($p) {
                $exe = Join-Path $p '7z.exe'
                if (Test-Path -LiteralPath $exe) { return $exe }
            }
        }
    }
    # 2) 常规安装位置
    $cands = @(
        "$env:ProgramFiles\7-Zip\7z.exe",
        "${env:ProgramFiles(x86)}\7-Zip\7z.exe",
        "$env:LOCALAPPDATA\Programs\7-Zip\7z.exe"
    )
    foreach ($c in $cands) { if (Test-Path -LiteralPath $c) { return $c } }
    # 3) PATH
    $cmd = Get-Command 7z -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    # 4) 开始菜单快捷方式反查（绿色版常见：注册表里没有，只有个 .lnk）
    foreach ($menu in @("$env:ProgramData\Microsoft\Windows\Start Menu\Programs\7-Zip",
                        "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\7-Zip")) {
        if (-not (Test-Path -LiteralPath $menu)) { continue }
        $lnk = Get-ChildItem -LiteralPath $menu -Filter *.lnk -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $lnk) { continue }
        try {
            $sh = New-Object -ComObject WScript.Shell
            $target = $sh.CreateShortcut($lnk.FullName).TargetPath
            if ($target) {
                $exe = Join-Path (Split-Path $target -Parent) '7z.exe'
                if (Test-Path -LiteralPath $exe) { return $exe }
            }
        } catch { }
    }
    return $null
}

# ---------------------------------------------------------------- 开始
Say "DualGuard Release 打包" 'step'
Say ("仓库根   {0}" -f $Root)
Say ("输出目录 {0}" -f $OutDir)
Say ("单卷上限 {0}MB（GitHub 单文件上限 2048MB）" -f $VolumeMB)

if (Test-Path -LiteralPath $OutDir) {
    $existing = Get-ChildItem -LiteralPath $OutDir -File -ErrorAction SilentlyContinue
    if ($existing -and -not $Force) {
        throw "输出目录里已有 $($existing.Count) 个文件：$OutDir`n确认要覆盖就加 -Force，或换一个 -OutDir。"
    }
} else {
    New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
}

$sevenZip = Find-7z
$use7z = $false
switch ($Format) {
    '7z' {
        if (-not $sevenZip) { throw "-Format 7z 但本机没找到 7-Zip。装一个：winget install --id 7zip.7zip -e，或者用 -Format zip。" }
        $use7z = $true
    }
    'zip' { $use7z = $false }
    default { $use7z = [bool]$sevenZip }
}
if ($use7z) { Say ("7-Zip  {0}  →  用 -v{1}m 分卷（安装方需要装 7-Zip）" -f $sevenZip, $VolumeMB) 'ok' }
else { Say "原生 zip + 按字节切分  →  安装方不需要任何工具" 'ok' }

$assets = New-Object System.Collections.Generic.List[object]

# ---------------- 资产 1：上游模型套件
if (-not $SkipSuite) {
    Say "资产 1/2：上游模型套件" 'step'
    $present = @()
    foreach ($s in $Suites) {
        if (Test-Path -LiteralPath $s) {
            $mb = (Get-ChildItem -LiteralPath $s -Recurse -File -Force |
                   Measure-Object Length -Sum).Sum / 1MB
            Say ("{0}  {1:N1}MB" -f (Split-Path $s -Leaf), $mb) 'ok'
            $present += $s
        } else {
            Say ("{0}  不存在，跳过" -f (Split-Path $s -Leaf)) 'warn'
        }
    }
    if ($present.Count -eq 0) { throw "两个模型套件目录都不存在，没法打包。检查 $Root 下有没有 鉴真模型/ 鉴真模型2/。" }

    $suiteBytes = 0
    foreach ($p in $present) { $suiteBytes += (Get-ChildItem -LiteralPath $p -Recurse -File -Force | Measure-Object Length -Sum).Sum }
    if ($use7z) { Test-FreeSpace $OutDir ($suiteBytes + 1GB) "分卷" }
    else { Test-FreeSpace $OutDir ($suiteBytes * 2 + 1GB) "临时 zip + 分卷（打完后删临时文件）" }

    if ($sevenZip) {
        $base = 'DualGuard-suite.7z'
        $target = Join-Path $OutDir $base
        Get-ChildItem -LiteralPath $OutDir -Filter "$base*" -ErrorAction SilentlyContinue | Remove-Item -Force
        Write-Host "   7z 压缩中（-mx1，onnx 压不动，快一点）..."
        # 注意：必须传目录本身，不能传 "目录\*"。带 \* 时 7z 只存目录里的内容，
        # 解出来 鉴真模型/ 这一层就没了，文件会散到工作区同级目录里去。
        $args = @('a', '-t7z', '-mx1', "-v$($VolumeMB)m", $target) + $present
        $out = & $sevenZip @args 2>&1
        if ($LASTEXITCODE -ne 0) { throw "7z 失败（退出码 $LASTEXITCODE）：`n$($out -join "`n")" }
        $parts = Get-ChildItem -LiteralPath $OutDir -Filter "$base.0*" | Sort-Object Name
        $format = '7z'
    } else {
        $base = 'DualGuard-suite.zip'
        $tmp = Join-Path $env:TEMP ("dua_" + [guid]::NewGuid().ToString('N') + ".zip")
        Write-Host "   打包中（NoCompression，纯拷贝）..."
        New-StoredZip -Sources $present -ZipPath $tmp
        # 记下整包哈希：安装端把分卷拼回来之后能直接验证拼接是否正确
        $whole = Get-Sha256 $tmp
        Write-Host "   切分中..."
        $names = Split-File -Path $tmp -Base (Join-Path $OutDir $base) -Chunk $ChunkSize
        Remove-Item -LiteralPath $tmp -Force
        $parts = $names | ForEach-Object { Get-Item -LiteralPath $_ }
        $format = 'zip-split'
    }

    $list = @()
    foreach ($p in $parts) {
        $list += [ordered]@{
            file   = $p.Name
            bytes  = $p.Length
            sha256 = Get-Sha256 $p.FullName
        }
        Say ("{0}  {1:N1}MB" -f $p.Name, ($p.Length / 1MB)) 'ok'
    }
    $entry = [ordered]@{
        role   = 'suite'
        format = $format
        base   = $base
        dest   = 'root'        # 装到工作区根（start_all.bat 与 check_env.py 都按这里找）
        parts  = $list
    }
    if ($whole) { $entry['archive_sha256'] = $whole }
    $assets.Add($entry)
}

# ---------------- 资产 2：客户端 exe
if (-not $SkipExe) {
    Say "资产 2/2：客户端 exe" 'step'
    if (-not (Test-Path -LiteralPath $Dist)) { throw "找不到 $Dist" }
    $exeFiles = Get-ChildItem -LiteralPath $Dist -Recurse -File -Force
    $distMB = ($exeFiles | Measure-Object Length -Sum).Sum / 1MB
    Say ("{0}  {1} 个文件  {2:N1}MB" -f '素材与源码\dist', $exeFiles.Count, $distMB) 'ok'
    if ($distMB -lt 1) { throw "dist 只有 $distMB MB，像是个空壳目录（打包前先跑一次 PyInstaller）。" }

    $name = 'DualGuard-client-exe.zip'
    $zipPath = Join-Path $OutDir $name
    if (Test-Path -LiteralPath $zipPath) { Remove-Item -LiteralPath $zipPath -Force }
    # exe/dll/pyd 的 Deflate 压缩率是 2~3 倍（实测 442.5MB → 约 170MB），
    # 与 onnx 权重相反；这里花十几秒换掉 270MB 下载量，划算。
    Write-Host "   打包中（Deflate：exe/dll 压得动）..."
    New-StoredZip -Sources @($Dist) -ZipPath $zipPath -NoBasePrefix `
        -Level ([System.IO.Compression.CompressionLevel]::Optimal)
    $item = Get-Item -LiteralPath $zipPath
    Say ("{0}  {1:N1}MB" -f $item.Name, ($item.Length / 1MB)) 'ok'
    $whole = Get-Sha256 $zipPath
    $assets.Add([ordered]@{
            role           = 'client'
            format         = 'zip'
            base           = $name
            dest           = '素材与源码/dist'
            archive_sha256 = $whole
            parts          = @([ordered]@{ file = $item.Name; bytes = $item.Length; sha256 = $whole })
        })
}

if ($assets.Count -eq 0) { throw "两个资产都被 -SkipSuite / -SkipExe 跳过了，什么都没打。" }

# ---------------- 随附文件
Say "随附文件" 'step'

$inst = Join-Path $PSScriptRoot 'install_from_release.ps1'
if (Test-Path -LiteralPath $inst) {
    Copy-Item -LiteralPath $inst -Destination $OutDir -Force
    Say "install_from_release.ps1" 'ok'
} else {
    Say "install_from_release.ps1 不在 tools\ 里，团队将只能手动解压" 'warn'
}

$sample = Join-Path $Root '素材与源码\secrets.sample.bat'
if (Test-Path -LiteralPath $sample) {
    Copy-Item -LiteralPath $sample -Destination (Join-Path $OutDir 'secrets.sample.bat') -Force
    Say "secrets.sample.bat（模板，不含真实 key）" 'ok'
}

$manifest = [ordered]@{
    name    = 'DualGuard'
    built   = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
    volume  = "${VolumeMB}MB"
    assets  = $assets
}
$manifestPath = Join-Path $OutDir 'MANIFEST.json'
# PS 5.1 的 Set-Content -Encoding UTF8 会写 BOM，JSON 带 BOM 会让严格解析器报错
# （3号 解析 MANIFEST 时踩过），这里显式用无 BOM 的 UTF8
[System.IO.File]::WriteAllText($manifestPath, ($manifest | ConvertTo-Json -Depth 6), (New-Object System.Text.UTF8Encoding($false)))
Say "MANIFEST.json" 'ok'

# SHA256SUMS.txt：和 sha256sum 同格式，别人也能用 certutil/git bash 自校验
$sumLines = foreach ($a in $assets) {
    foreach ($p in $a.parts) { "$($p.sha256)  $($p.file)" }
}
$sumLines | Set-Content -LiteralPath (Join-Path $OutDir 'SHA256SUMS.txt') -Encoding ASCII
Say "SHA256SUMS.txt（$($sumLines.Count) 行）" 'ok'

# 使用说明
# 套件那一行必须按**实际打包的内容**写：2026-12-01 删掉 v2.0 之后本脚本原来那句
# "鉴真模型/ + 鉴真模型2/，约 4.7GB" 就成了假话（说明里写着包里有、包里其实没有）。
$suiteAsset = @($assets | Where-Object { $_.role -eq 'suite' })
if ($suiteAsset.Count -gt 0) {
    $sa    = $suiteAsset[0]
    $smb   = (($sa.parts | ForEach-Object { $_.bytes } | Measure-Object -Sum).Sum) / 1MB
    $names = ($present | ForEach-Object { Split-Path $_ -Leaf }) -join ' + '
    $suiteDesc = '- `' + $sa.base + '.*`：上游模型套件 `' + $names + '/`，共 ' + $sa.parts.Count +
                 ' 卷 / ' + ('{0:N1}' -f $smb) + ' MB。**仓库里没有**（超 GitHub 限制），只能从这里下。'
    $verifyName = $sa.parts[0].file
} else {
    $suiteDesc = '- 本次没有打包上游模型套件（`-SkipSuite`），只更新客户端。'
    $verifyName = 'DualGuard-client-exe.zip'
}
$assetLines = foreach ($a in $assets) {
    $total = ($a.parts | ForEach-Object { $_.bytes } | Measure-Object -Sum).Sum / 1MB
    "| $($a.base) | $($a.parts.Count) 卷 | {0:N1} MB | $($a.format) |" -f $total
}
$usage = @"
# DualGuard Release 附件 · 使用说明

打包时间：$((Get-Date).ToString('yyyy-MM-dd HH:mm:ss'))
单卷上限：${VolumeMB}MB（GitHub 单文件上限 2048MB，留了余量）

## 包里有什么

| 资产 | 卷数 | 总大小 | 格式 |
|---|---|---|---|
$($assetLines -join "`n")

$suiteDesc
- `DualGuard-client-exe.zip`：打包好的客户端 `素材与源码/dist`（含 ShenYingGuard.exe）。
- `secrets.sample.bat`：配置模板。真实 key 不在包里，找项目负责人要。
- 样本视频**不公开**：真人画面与声音属于生物特征，不上传任何公开位置。

## 怎么装（三步）

把下载的文件全部放进同一个文件夹，然后：

``````
powershell -ExecutionPolicy Bypass -File install_from_release.ps1
``````

脚本会：校验每个分卷的 SHA256 → 拼回一个压缩包 → 解到正确位置（模型放到仓库的同级目录，exe 放进 `素材与源码/dist`）→ 检查 `secrets.bat` → 跑 `check_env.py` 复检。

装了就跳过校验（不推荐）：

``````
powershell -ExecutionPolicy Bypass -File install_from_release.ps1 -SkipVerify
``````

仓库不在默认位置就显式指定：

``````
powershell -ExecutionPolicy Bypass -File install_from_release.ps1 -Workspace "D:\work\DualGuard"
``````

## 装完还要做什么

1. `secrets.bat` 里三把 key 填上（`SHENYING_RECHECK_KEY` / `SHENYING_AUDIO_RECHECK_KEY` / `SHENYING_TOKEN`）。仍是 `change-me` 的话 `check_env.py` 会一直 WARN。
2. 两个 conda 环境：`shenying`（本项目服务端）与 `rhai`（上游套件）。没有就走演示模式：
   ````
   set SHENYING_FACE_BACKEND=plugin
   set SHENYING_FACE_PLUGIN=server.core.face.mock:analyze
   ````
   界面能跑，分数是哈希假值。
3. 双击 `自检环境.bat`，等到 0 个致命项再开会。

## 分卷注意事项

- **少一卷就解不开**。`.001` 被打断的话，后面的卷全废，重下一次。
- 分卷顺序按文件名排序，别改名字（`...7z.001` 必须还是 `.001`）。
- 想自己校验：`certutil -hashfile $verifyName SHA256`，和 `SHA256SUMS.txt` 对。
"@
$usage | Set-Content -LiteralPath (Join-Path $OutDir '使用说明.md') -Encoding UTF8
Say "使用说明.md" 'ok'

# ---------------- 汇总
Say "打包完成" 'step'
$totalAll = 0
Get-ChildItem -LiteralPath $OutDir -File | Sort-Object Name | ForEach-Object {
    $totalAll += $_.Length
    Say ("{0,-34} {1,9:N1} MB" -f $_.Name, ($_.Length / 1MB))
}
Say ("合计 {0:N2} GB  →  {1}" -f ($totalAll / 1GB), $OutDir)

Write-Host @"

下一步：上传到 GitHub Release
  1. 打开 https://github.com/ZaKo333/DualGuard/releases/new
  2. Tag 填 v1.0.0（或自定），标题写 "v1.0.0 · 首次发布"
  3. 把 $OutDir 里**除 SHA256SUMS.txt 之外**的文件全部拖进附件区（分卷要全传）
  4. 发布后把 SHA256SUMS.txt 的内容贴进 Release 正文，方便别人自校验

说明：脚本不联网。装了 gh CLI 可以直接：gh release create v1.0.0 --title "v1.0.0" --notes-file <说明> <分卷...>
"@ -ForegroundColor DarkGray
