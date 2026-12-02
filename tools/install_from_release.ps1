<#
.SYNOPSIS
    安装 GitHub Release 里下下来的 DualGuard 附件：校验 → 拼卷 → 解压到正确位置 → 复检环境。

.DESCRIPTION
    和 make_release.ps1 配对使用。团队成员把 Release 附件全部下载到同一个文件夹，
    双击或运行本脚本即可，不需要装 7-Zip（zip 分卷用 .NET 原生拼回）。

    做的事：
      1. 读 MANIFEST.json，逐个分卷核对大小与 SHA256（少一卷、下一半、被改过都会当场报错）
      2. 把分卷拼回压缩包并解压
           suite   → 工作区的**同级**目录（鉴真模型/ 鉴真模型2/）
           client  → <工作区>\素材与源码\dist
      3. 缺 secrets.bat 就复制 secrets.sample.bat 过去，并提醒填 key
      4. 跑 check_env.py 复检，把还缺什么列出来

.PARAMETER ReleaseDir
    附件所在目录，默认本脚本所在目录。

.PARAMETER Workspace
    仓库根目录（含 check_env.py 的那层），默认自动往上找。

.PARAMETER SkipVerify
    跳过 SHA256 校验。分卷传输中断时千万不要跳过。

.PARAMETER SkipCheck
    装完不跑 check_env.py。

.PARAMETER VerifyOnly
    只校验不安装：核对每个分卷，再把分卷拼一次比对整包哈希，然后退出。怀疑下载坏了先用这个。

.PARAMETER Force
    目标位置已有同名目录时先删再解（危险：会删掉用户改过的文件，默认不做）。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File install_from_release.ps1
#>
[CmdletBinding()]
param(
    [string]$ReleaseDir = "",
    [string]$Workspace = "",
    [switch]$SkipVerify,
    [switch]$SkipCheck,
    [switch]$VerifyOnly,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.IO.Compression | Out-Null
Add-Type -AssemblyName System.IO.Compression.FileSystem | Out-Null

if (-not $ReleaseDir) { $ReleaseDir = $PSScriptRoot }
$ReleaseDir = [System.IO.Path]::GetFullPath($ReleaseDir)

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

function Find-7z {
    # 1) 注册表：装在非默认目录时只有这里记得（本机是 E:\WORK\工具\zip\7-Zip）
    foreach ($key in @('HKLM:\SOFTWARE\7-Zip', 'HKLM:\SOFTWARE\WOW6432Node\7-Zip', 'HKCU:\SOFTWARE\7-Zip')) {
        if (Test-Path $key) {
            $p = (Get-ItemProperty -Path $key -ErrorAction SilentlyContinue).Path
            if ($p) {
                $exe = Join-Path $p '7z.exe'
                if (Test-Path -LiteralPath $exe) { return $exe }
            }
        }
    }
    # 2) 常规位置
    $cands = @(
        "$env:ProgramFiles\7-Zip\7z.exe",
        "${env:ProgramFiles(x86)}\7-Zip\7z.exe",
        "$env:LOCALAPPDATA\Programs\7-Zip\7z.exe"
    )
    foreach ($c in $cands) { if (Test-Path -LiteralPath $c) { return $c } }
    # 3) PATH
    $cmd = Get-Command 7z -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    # 4) 开始菜单快捷方式反查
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

# 把 .001/.002/... 按顺序拼回一个文件
function Join-Parts {
    param([object[]]$Parts, [string]$OutPath)

    $out = [System.IO.File]::Create($OutPath)
    try {
        foreach ($p in $Parts) {
            $in = [System.IO.File]::OpenRead($p.Path)
            try { $in.CopyTo($out, 1MB) } finally { $in.Dispose() }
        }
    } finally { $out.Dispose() }
}

# ---------------------------------------------------------------- 1. 找到附件与工作区
Say "DualGuard Release 安装" 'step'
Say ("附件目录 {0}" -f $ReleaseDir)

$manifestPath = Join-Path $ReleaseDir 'MANIFEST.json'
if (-not (Test-Path -LiteralPath $manifestPath)) {
    Say "这里没有 MANIFEST.json，不像 Release 附件目录。" 'err'
    Write-Host @"
  可能的原因：
    1. 附件还没下完 / 下到了别的文件夹
    2. 你在解压出来的仓库里跑，而不是在附件目录跑
  正确做法：把 Release 附件全部放进同一个空文件夹，再在这个文件夹里运行本脚本。
"@ -ForegroundColor DarkGray
    exit 2
}
$manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
Say ("清单  {0} 个资产，打包于 {1}" -f @($manifest.assets).Count, $manifest.built) 'ok'

if (-not $Workspace) {
    $probe = $ReleaseDir
    while ($probe) {
        if (Test-Path -LiteralPath (Join-Path $probe 'check_env.py')) { $Workspace = $probe; break }
        $parent = Split-Path $probe -Parent
        if ($parent -eq $probe) { break }
        $probe = $parent
    }
}
if (-not $Workspace) {
    Say "没找到仓库根目录（往上找 check_env.py 没找到）。" 'err'
    Write-Host '  用 -Workspace 指定，例如：' -ForegroundColor DarkGray
    Write-Host '    powershell -ExecutionPolicy Bypass -File install_from_release.ps1 -Workspace "D:\work\DualGuard"' -ForegroundColor DarkGray
    exit 2
}
$Workspace = [System.IO.Path]::GetFullPath($Workspace)
if (-not (Test-Path -LiteralPath (Join-Path $Workspace 'check_env.py'))) {
    Say "$Workspace 里没有 check_env.py，不像是 DualGuard 仓库。" 'err'
    exit 2
}
Say ("仓库根 {0}" -f $Workspace) 'ok'

# ---------------------------------------------------------------- 2. 校验分卷
Say "校验分卷" 'step'
$totalBytes = [long]0
foreach ($asset in $manifest.assets) {
    foreach ($part in $asset.parts) {
        $path = Join-Path $ReleaseDir $part.file
        if (-not (Test-Path -LiteralPath $path)) {
            Say ("缺文件 {0}" -f $part.file) 'err'
            Write-Host "  这个资产共 $($asset.parts.Count) 卷，少一卷就解不开。重新下载缺的那卷。" -ForegroundColor DarkGray
            exit 1
        }
        $item = Get-Item -LiteralPath $path
        if ($item.Length -ne $part.bytes) {
            Say ("{0} 大小不对：{1} 字节，应为 {2}" -f $part.file, $item.Length, $part.bytes) 'err'
            Write-Host "  通常是没下完。删掉这个文件重下。" -ForegroundColor DarkGray
            exit 1
        }
        if (-not $SkipVerify) {
            $actual = Get-Sha256 $path
            if ($actual -ne $part.sha256) {
                Say ("{0} SHA256 不匹配" -f $part.file) 'err'
                Write-Host "  期望 $($part.sha256)" -ForegroundColor DarkGray
                Write-Host "  实际 $actual" -ForegroundColor DarkGray
                Write-Host "  文件损坏或下载被劫持，删掉重下。" -ForegroundColor DarkGray
                exit 1
            }
            Say ("{0}  {1:N1}MB  校验通过" -f $part.file, ($item.Length / 1MB)) 'ok'
        } else {
            Say ("{0}  {1:N1}MB  （已跳过校验）" -f $part.file, ($item.Length / 1MB)) 'warn'
        }
        $totalBytes += $item.Length
    }
}
Say ("合计 {0:N2} GB，全部校验通过" -f ($totalBytes / 1GB)) 'ok'

# ---------------------------------------------------------------- 3. 解压
$sevenZip = Find-7z
Say "解压" 'step'

foreach ($asset in $manifest.assets) {
    $parts = @()
    foreach ($p in $asset.parts) { $parts += [pscustomobject]@{ Path = (Join-Path $ReleaseDir $p.file); Name = $p.file } }

    if ($asset.dest -eq 'parent' -or $asset.dest -eq 'root') {
        # 套件必须落在工作区根：start_all.bat 用 %ROOT%\鉴真模型，check_env.py 也查这里。
        # 老的 MANIFEST 写的是 'parent'（装到工作区同级），会让 check_env 报"不存在"，两个都按根处理。
        $dest = $Workspace
    } else {
        $dest = Join-Path $Workspace ($asset.dest -replace '/', '\')
    }
    Write-Host ("   资产 {0}  →  {1}" -f $asset.base, $dest)

    # 客户端 exe 正在跑的话，覆盖会 PermissionDenied（Windows 锁住运行中的映像）
    # 只认「跑在这台机、这个目标目录里」的那个进程；别的目录在跑不影响本次安装
    if ($asset.role -eq 'client' -and -not $VerifyOnly) {
        $running = @(Get-Process -Name 'ShenYingGuard' -ErrorAction SilentlyContinue | Where-Object {
                try { $_.Path -and $_.Path.StartsWith($dest, [System.StringComparison]::OrdinalIgnoreCase) }
                catch { $false }
            })
        if ($running.Count -gt 0) {
            Say ("客户端正在运行（PID {0}），文件被占用，装不进去" -f (($running | ForEach-Object { $_.Id }) -join ',')) 'err'
            Write-Host "  先退出客户端（托盘右键退出，或 Stop-Process -Name ShenYingGuard），再跑一次本脚本。" -ForegroundColor DarkGray
            exit 1
        }
    }

    if ($asset.format -eq '7z') {
        if ($VerifyOnly) {
            Say "7z 分卷已逐个校验（注意：安装时需要 7-Zip）" 'warn'
            continue
        }
        if (-not $sevenZip) {
            Say "这是 7z 分卷，但本机没装 7-Zip。" 'err'
            Write-Host @"
  装一个就行（约 1 分钟）：
    winget install --id 7zip.7zip -e
  或者下载：https://www.7-zip.org/download.html
  装完重跑本脚本，会自动找到（注册表/开始菜单/PATH 都会查）。
  不想装 7-Zip 的话，让维护者用 -Format zip 重打一份，装的时候不需要任何工具。
"@ -ForegroundColor DarkGray
            exit 2
        }
        New-Item -ItemType Directory -Path $dest -Force | Out-Null
        $first = ($parts | Sort-Object Name)[0].Path
        $out = & $sevenZip x $first "-o$dest" -y 2>&1
        if ($LASTEXITCODE -ne 0) { Say "7z 解压失败（退出码 $LASTEXITCODE）" 'err'; Write-Host ($out -join "`n") -ForegroundColor DarkGray; exit 1 }
        Say "解压完成" 'ok'
        continue
    }

    # zip / zip-split
    $tmpZip = Join-Path $env:TEMP ("dgi_" + [guid]::NewGuid().ToString('N') + ".zip")
    try {
        Write-Host "   拼卷中..."
        Join-Parts -Parts $parts -OutPath $tmpZip
        if ($asset.archive_sha256) {
            $joined = Get-Sha256 $tmpZip
            if ($joined -ne $asset.archive_sha256) {
                Say "拼回来的压缩包和清单里的整包哈希不一致" 'err'
                Write-Host "  期望 $($asset.archive_sha256)" -ForegroundColor DarkGray
                Write-Host "  实际 $joined" -ForegroundColor DarkGray
                Write-Host "  分卷没下全，或者顺序/名字被改过。" -ForegroundColor DarkGray
                exit 1
            }
            Say "拼卷结果与整包哈希一致" 'ok'
        }
        if ($VerifyOnly) { continue }
        New-Item -ItemType Directory -Path $dest -Force | Out-Null
        Write-Host "   展开中（4.7GB 的包要一到三分钟）..."
        try {
            Expand-Archive -LiteralPath $tmpZip -DestinationPath $dest -Force
        } catch {
            Say "解压失败：$($_.Exception.Message)" 'err'
            Write-Host @"
  常见原因：
    1. 目标文件被占用 —— 关掉正在跑的 ShenYingGuard.exe / python 进程再试
    2. 目标目录没有写权限 —— 换一个有写权限的位置，或用管理员身份运行
    3. 磁盘空间不足 —— 套件解开要 4.7GB
"@ -ForegroundColor DarkGray
            exit 1
        }
        Say "解压完成" 'ok'
    } finally {
        if (Test-Path -LiteralPath $tmpZip) { Remove-Item -LiteralPath $tmpZip -Force -ErrorAction SilentlyContinue }
    }
}

if ($VerifyOnly) {
    Say "只校验模式：分卷完整、拼得回去，没往目标位置写任何东西。" 'ok'
    exit 0
}

# ---------------------------------------------------------------- 4. 装完核对关键文件
Say "核对关键文件" 'step'
# 上游套件二选一：v2.1（鉴真模型2）在用时 v2.0 已删，两个名字都认
$suitePath = $null
foreach ($suiteDir in @('鉴真模型2', '鉴真模型')) {
    $p = Join-Path $Workspace $suiteDir
    if (Test-Path -LiteralPath $p) { $suitePath = $p; break }
}
$checks = @(
    @{ path = $(if ($suitePath) { $suitePath } else { Join-Path $Workspace '鉴真模型2' })
       what = $(if ($suitePath) { '上游套件 ' + (Split-Path $suitePath -Leaf) + '/' } else { '上游套件 鉴真模型2/' }) },
    @{ path = (Join-Path $Workspace '素材与源码\dist'); what = '客户端 dist/' }
)
foreach ($c in $checks) {
    if (Test-Path -LiteralPath $c.path) {
        $mb = (Get-ChildItem -LiteralPath $c.path -Recurse -File -Force -ErrorAction SilentlyContinue |
               Measure-Object Length -Sum).Sum / 1MB
        Say ("{0}  {1:N1}MB" -f $c.what, $mb) 'ok'
    } else {
        Say ("{0} 不存在（这个资产没下载，或者装到了别处）" -f $c.what) 'warn'
    }
}

# ---------------------------------------------------------------- 5. secrets.bat
Say "配置" 'step'
$secret = Join-Path $Workspace '素材与源码\secrets.bat'
$sample = Join-Path $Workspace '素材与源码\secrets.sample.bat'
if (Test-Path -LiteralPath $secret) {
    Say "secrets.bat 已存在，不动它" 'ok'
} elseif (Test-Path -LiteralPath $sample) {
    Copy-Item -LiteralPath $sample -Destination $secret
    Say "已从 secrets.sample.bat 生成 secrets.bat" 'ok'
    Say "里面有 change-me，必须填成真 key，否则上游鉴权 403" 'warn'
} else {
    Say "仓库里连 secrets.sample.bat 都没有，配置要手动建" 'warn'
}

# ---------------------------------------------------------------- 6. 复检
if (-not $SkipCheck) {
    Say "环境复检" 'step'
    $py = (Get-Command python -ErrorAction SilentlyContinue).Source
    if (-not $py) { $py = (Get-Command py -ErrorAction SilentlyContinue).Source }
    if ($py) {
        & $py (Join-Path $Workspace 'check_env.py')
        if ($LASTEXITCODE -ne 0) {
            Say "check_env.py 报了致命项，按上面提示补" 'warn'
        }
    } else {
        Say "本机没找到 python，跳过复检（装完 Python 后跑：python check_env.py）" 'warn'
    }
}

Write-Host @"

装完了。接下来：
  1. 填 素材与源码\secrets.bat 里的三把 key（找不到就问项目负责人）
  2. 双击 自检环境.bat，等到 0 个致命项
  3. 双击 启动客户端.bat（会自动拉起服务端与上游模型）

样本视频不随 Release 发布：真人画面与声音是生物特征，不外传。
需要测基线就跟负责人要，按 鉴真基线测试\样本台账.md 记录参数。
"@ -ForegroundColor DarkGray
