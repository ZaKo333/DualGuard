<#
.SYNOPSIS
    DualGuard 一键装环境：conda 环境 → Python 依赖 → secrets.bat → 模型附件 → 后端档案 → 自检。

.DESCRIPTION
    从 git clone 下来只有代码（约 7MB），模型和客户端 exe 在 GitHub Release 里。
    本脚本把"能不能跑起来"这件事一次做完，任何一步失败都会明确告诉你怎么补：

      1. 找 conda（PATH / %USERPROFILE% / ProgramData / 常见自定义位置）
      2. 建两个环境：shenying（我们的服务端，FastAPI）、rhai（上游套件，Flask）
         已存在就跳过，不会覆盖你手动装过的东西
      3. 装依赖：requirements-server.txt / requirements-rhai.txt
      4. secrets.bat：没有就从 secrets.sample.bat 复制，并把 change-me 换成随机 key
         （本地自栈不需要真 key，只要服务端与上游两边一致即可）
      5. 模型附件：缺 鉴真模型/ 就用 GitHub API 下最新 Release 再交给 install_from_release.ps1
         已有本地套件时用 -SuiteRoot 直接建 junction，省 2.3GB 下载
      6. 生成 configs\backend.bat（端口 + 套件路径，backends.py use v21）
      7. 跑 check_env.py，把还缺什么列出来

.PARAMETER SkipEnv
    不建 conda 环境、不装依赖（已经手装过的人用）。

.PARAMETER SkipModels
    不下载模型（只想先看看代码的人用）。此时启动会停在"找不到上游套件"。

.PARAMETER SuiteRoot
    已有上游套件的目录（本机其他项目 / 手工解压的）。给了就不下载，直接建 junction。

.PARAMETER NoSelfCheck
    装完不跑 check_env.py。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File tools\setup.ps1
    powershell -ExecutionPolicy Bypass -File tools\setup.ps1 -SkipModels
    powershell -ExecutionPolicy Bypass -File tools\setup.ps1 -SuiteRoot "D:\models\鉴真模型"
#>
[CmdletBinding()]
param(
    [string]$EnvServer     = 'shenying',
    [string]$EnvUpstream   = 'rhai',
    [string]$PythonVersion = '3.11',
    [switch]$SkipEnv,
    [switch]$SkipModels,
    [string]$SuiteRoot     = '',
    [switch]$NoSelfCheck,
    [string]$IndexUrl      = 'https://pypi.tuna.tsinghua.edu.cn/simple',
    [string]$Repo          = 'ZaKo333/DualGuard'
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Src  = Join-Path $Root '程序'

function Say {
    param([string]$Msg, [string]$Kind = 'info')
    switch ($Kind) {
        'step'  { Write-Host "`n== $Msg" -ForegroundColor Cyan }
        'ok'    { Write-Host "   [OK]   $Msg" -ForegroundColor Green }
        'warn'  { Write-Host "   [WARN] $Msg" -ForegroundColor Yellow }
        'err'   { Write-Host "   [ERR]  $Msg" -ForegroundColor Red }
        default { Write-Host "   $Msg" -ForegroundColor Gray }
    }
}

function Fail([string]$Msg, [string]$How) {
    Say $Msg 'err'
    if ($How) { Write-Host "`n   怎么补：$How" -ForegroundColor Yellow }
    exit 1
}

# 外部命令统一走 Start-Process。
# 原因：PS 5.1 里 `& exe ... 2>&1 | Out-Host` 会把子进程的 stderr 变成 ErrorRecord，
# 叠加 $ErrorActionPreference='Stop' 会直接抛终止错误、跳过后面的 Fail 提示，
# 表现成"脚本跑到一半无声退出"（pip / conda 往 stderr 写进度就会触发）。
function Invoke-Exe {
    param(
        [Parameter(Mandatory)][string]$File,
        [string[]]$Arguments = @(),
        [string]$FailMsg,
        [string]$FailHow = ''
    )
    $p = Start-Process -FilePath $File -ArgumentList $Arguments -NoNewWindow -Wait -PassThru
    if ($null -eq $p.ExitCode) { return 0 }
    if ($p.ExitCode -ne 0 -and $FailMsg) { Fail "$FailMsg（退出码 $($p.ExitCode)）。" $FailHow }
    return $p.ExitCode
}

# ---------------------------------------------------------------- 0. 位置自检
Say 'DualGuard 环境安装' 'step'
Say "项目根：$Root"
if (-not (Test-Path (Join-Path $Src 'requirements-server.txt'))) {
    Fail "这个脚本要放在 <项目根>\tools\ 下运行，但 $Src\requirements-server.txt 不存在。" '确认解压/克隆完整，目录没有被改名。'
}

# ---------------------------------------------------------------- 1. 找 conda
function Find-Conda {
    $cands = @()
    $cmd = Get-Command conda -ErrorAction SilentlyContinue
    if ($cmd) { $cands += $cmd.Source }
    $cands += @(
        "$env:USERPROFILE\miniconda3\Scripts\conda.exe",
        "$env:USERPROFILE\anaconda3\Scripts\conda.exe",
        "$env:USERPROFILE\miniforge3\Scripts\conda.exe",
        "$env:ProgramData\miniconda3\Scripts\conda.exe",
        "$env:ProgramData\anaconda3\Scripts\conda.exe",
        "$env:LOCALAPPDATA\miniconda3\Scripts\conda.exe"
    )
    # 常见非默认盘位（本机就是 E:\WORK\anaconda3）。不存在的盘符直接跳过：
    # Join-Path 遇到 F: 这种空光驱会抛 DriveNotFoundException。
    foreach ($d in @('C:\', 'D:\', 'E:\', 'F:\', 'G:\')) {
        if (-not (Test-Path -LiteralPath $d)) { continue }
        foreach ($sub in @('anaconda3', 'miniconda3', 'ProgramData\anaconda3', 'ProgramData\miniconda3')) {
            if ($d -eq 'C:\' -and $sub -like 'ProgramData*') { continue }
            $cands += (Join-Path $d ($sub + '\Scripts\conda.exe'))
        }
    }
    foreach ($c in $cands) {
        if ($c -and (Test-Path $c)) { return $c }
    }
    return $null
}

$Conda = Find-Conda
if (-not $Conda) {
    Fail '没找到 conda。' '装 Miniconda（https://docs.conda.io/en/latest/miniconda.html）后重跑；或者手工建环境后加 -SkipEnv。'
}
Say "conda：$Conda" 'ok'

function Get-EnvPrefix([string]$Name) {
    $json = (& $Conda env list --json 2>$null) -join "`n"
    try { $obj = $json | ConvertFrom-Json } catch { return $null }
    foreach ($p in $obj.envs) {
        if ((Split-Path $p -Leaf) -eq $Name) { return $p }
    }
    return $null
}

function Get-EnvPython([string]$Name) {
    $prefix = Get-EnvPrefix $Name
    if (-not $prefix) { return $null }
    $exe = Join-Path $prefix 'python.exe'
    if (Test-Path $exe) { return $exe }
    return $null
}

# ---------------------------------------------------------------- 2. 建环境
function Ensure-Env([string]$Name, [string]$Req) {
    $py = Get-EnvPython $Name
    if ($py) {
        Say "环境 $Name 已存在：$py" 'ok'
    } else {
        Say "创建环境 $Name（python=$PythonVersion，源 conda-forge）..."
        # 显式指定 conda-forge：新版 conda 走官方默认源会要求接受 ToS，非交互会卡住；
        # conda-forge 没这道门，也不改用户全局 channel 配置。
        $null = Invoke-Exe $Conda @('create', '-y', '-n', $Name, '-c', 'conda-forge', "python=$PythonVersion") `
            "conda create -n $Name 失败" '换国内源或检查网络后重跑；也可手工 conda create 后加 -SkipEnv。'
        $py = Get-EnvPython $Name
        if (-not $py) { Fail "环境 $Name 建完了但找不到 python.exe。" 'conda env list 看看实际路径，必要时在 secrets.bat 里手工写 PY_SY / PY_RHAI。' }
        Say "环境 $Name 就绪：$py" 'ok'
    }
    if ($Req) {
        $reqPath = Join-Path $Src $Req
        if (Test-Path $reqPath) {
            Say "装依赖 $Req（$Name）... 首次可能要几分钟"
            $null = Invoke-Exe $py @('-m', 'pip', 'install', '--upgrade', 'pip', '--quiet', '--disable-pip-version-check')
            $null = Invoke-Exe $py @('-m', 'pip', 'install', '-r', $reqPath, '-i', $IndexUrl, '--disable-pip-version-check') `
                "$Name 装依赖失败" "手工装：`"$py`" -m pip install -r `"$reqPath`""
            Say "$Name 依赖装好" 'ok'
        } else {
            Say "缺 $Req，跳过" 'warn'
        }
    }
    return $py
}

if ($SkipEnv) {
    Say '按 -SkipEnv 跳过环境创建与依赖安装' 'warn'
} else {
    Say 'Python 环境' 'step'
    Ensure-Env $EnvServer   'requirements-server.txt' | Out-Null
    Ensure-Env $EnvUpstream 'requirements-rhai.txt'   | Out-Null
}
$pyServer   = Get-EnvPython $EnvServer
$pyUpstream = Get-EnvPython $EnvUpstream
if (-not $pyServer)   { $pyServer   = 'python' ; Say "找不到 $EnvServer 的解释器，退回 PATH 里的 python" 'warn' }
if (-not $pyUpstream) { $pyUpstream = $pyServer; Say "找不到 $EnvUpstream 的解释器，退回 $pyServer" 'warn' }

# ---------------------------------------------------------------- 3. secrets.bat
Say 'secrets.bat' 'step'
$Secrets  = Join-Path $Src 'secrets.bat'
$Sample   = Join-Path $Src 'secrets.sample.bat'
function New-Key { ([Guid]::NewGuid().ToString('N') + [Guid]::NewGuid().ToString('N')).Substring(0, 32) }

if (-not (Test-Path $Secrets)) {
    if (-not (Test-Path $Sample)) { Fail '既没有 secrets.bat 也没有 secrets.sample.bat。' '从仓库重新取回 secrets.sample.bat。' }
    Copy-Item $Sample $Secrets -Force
    $txt = [System.IO.File]::ReadAllText($Secrets, [System.Text.Encoding]::ASCII)
    $txt = $txt.Replace('SHENYING_RECHECK_KEY=change-me', "SHENYING_RECHECK_KEY=$(New-Key)")
    $txt = $txt.Replace('SHENYING_LIVENESS_KEY=change-me', "SHENYING_LIVENESS_KEY=$(New-Key)")
    [System.IO.File]::WriteAllText($Secrets, $txt, [System.Text.Encoding]::ASCII)
    Say '已从模板生成 secrets.bat，并把 change-me 换成随机 key' 'ok'
} else {
    Say 'secrets.bat 已存在，保留你原有的值' 'ok'
}

function Set-BatVar([string]$File, [string]$Name, [string]$Value) {
    $enc  = [System.Text.Encoding]::ASCII
    $lines = @()
    if (Test-Path $File) { $lines = [System.IO.File]::ReadAllLines($File, $enc) }
    $pat = '^\s*set\s+"?' + [regex]::Escape($Name) + '='
    $hit = $false
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match $pat) { $lines[$i] = "set `"$Name=$Value`""; $hit = $true }
    }
    if (-not $hit) { $lines += "set `"$Name=$Value`"" }
    [System.IO.File]::WriteAllLines($File, $lines, $enc)
}

if ($pyServer -ne 'python')   { Set-BatVar $Secrets 'PY_SY'   $pyServer }
if ($pyUpstream -ne 'python') { Set-BatVar $Secrets 'PY_RHAI' $pyUpstream }
Say '已把解释器路径写进 secrets.bat（PY_SY / PY_RHAI）' 'ok'

# ---------------------------------------------------------------- 4. 模型附件
Say '上游模型附件' 'step'
$suiteRel = 'RealHuman-Detection-Suite'
function Test-Suite([string]$Base) {
    if (-not $Base) { return $false }
    foreach ($v in @('RealHuman-Detection-Suite-v2.1', 'RealHuman-Detection-Suite-v2.0')) {
        if (Test-Path (Join-Path $Base "$v\$suiteRel\rh-ai-detector\app.py")) { return $true }
    }
    return $false
}

$suiteOk = (Test-Suite (Join-Path $Root '鉴真模型')) -or (Test-Suite (Join-Path $Root '鉴真模型'))

if ($suiteOk) {
    Say '本机已有上游套件，跳过下载' 'ok'
} elseif ($SuiteRoot) {
    if (-not (Test-Suite $SuiteRoot)) {
        Fail "-SuiteRoot 指到 $SuiteRoot，但里面没有 …\rh-ai-detector\app.py。" '指到含 RealHuman-Detection-Suite-v2.x 的那层目录。'
    }
    $leaf = Split-Path $SuiteRoot -Leaf
    $link = Join-Path $Root $leaf
    if (Test-Path $link) {
        Say "$link 已存在，直接使用" 'ok'
    } else {
        $null = Invoke-Exe $env:ComSpec @('/c', 'mklink', '/J', "`"$link`"", "`"$SuiteRoot`"") `
            '建 junction 失败' "手工复制：把 `"$SuiteRoot`" 整个拷到 $Root"
        Say "已建 junction：$link → $SuiteRoot" 'ok'
    }
} elseif ($SkipModels) {
    Say '按 -SkipModels 跳过模型下载（启动时会在"找不到上游套件"停下）' 'warn'
} else {
    Say "从 github.com/$Repo 取最新 Release 的模型附件（约 1.8GB）..."
    $relDir = Join-Path $Root 'release'
    New-Item -ItemType Directory -Force -Path $relDir | Out-Null
    try {
        $rel = Invoke-RestMethod -Uri "https://api.github.com/repos/$Repo/releases/latest" `
                                 -Headers @{ 'User-Agent' = 'DualGuard-setup' } -TimeoutSec 30
    } catch {
        Fail "查最新 Release 失败：$($_.Exception.Message)" "浏览器打开 https://github.com/$Repo/releases ，手下附件到 $relDir 后运行 tools\install_from_release.ps1。"
    }
    $need = @()
    foreach ($a in $rel.assets) {
        if ($a.name -match '^(DualGuard-suite\.7z\.\d+|DualGuard-client-exe\.zip|MANIFEST\.json|SHA256SUMS\.txt|install_from_release\.ps1)$') { $need += $a }
    }
    if (-not $need) { Fail 'Release 里没找到预期的附件。' "手下去 https://github.com/$Repo/releases 。" }
    foreach ($a in $need) {
        $dst = Join-Path $relDir $a.name
        if ((Test-Path $dst) -and ((Get-Item $dst).Length -eq $a.size)) { Say "$($a.name) 已存在，跳过" 'ok'; continue }
        Say "下载 $($a.name)（$([math]::Round($a.size/1MB,1)) MB）..."
        $old = $ProgressPreference; $ProgressPreference = 'SilentlyContinue'
        try {
            Invoke-WebRequest -Uri $a.browser_download_url -OutFile $dst -UseBasicParsing -TimeoutSec 3600
        } finally { $ProgressPreference = $old }
        if (-not (Test-Path $dst)) { Fail "下载失败：$($a.name)" "手下去 $($a.browser_download_url)" }
        Say "$($a.name) 下载完成" 'ok'
    }
    $has7zPart = (Get-ChildItem $relDir -Filter '*.7z.*' -ErrorAction SilentlyContinue | Measure-Object).Count -gt 0
    if ($has7zPart) {
        $sevenZip = Get-Command 7z -ErrorAction SilentlyContinue
        if (-not $sevenZip) {
            foreach ($p in @("$env:ProgramFiles\7-Zip\7z.exe", "${env:ProgramFiles(x86)}\7-Zip\7z.exe", "$env:LOCALAPPDATA\Programs\7-Zip\7z.exe")) {
                if (Test-Path $p) { $sevenZip = $p; break }
            }
        }
        if (-not $sevenZip) {
            Say '这是 7z 分卷，但本机没装 7-Zip。' 'warn'
            Say '先跑：winget install --id 7zip.7zip -e   然后重跑本脚本（附件已下载，不会重复下）' 'warn'
            exit 2
        }
    }
    $installer = Join-Path $Root 'tools\install_from_release.ps1'
    if (-not (Test-Path $installer)) { Fail "缺 $installer。" '从仓库重新取回 tools\install_from_release.ps1。' }
    Say '解压并落位（校验 SHA256 → 拼卷 → 解压）...'
    $null = Invoke-Exe "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $installer, '-ReleaseDir', $relDir, '-Workspace', $Root) 'install_from_release.ps1 失败' "看它上面的报错；校验失败通常是某卷没下全，删掉 $relDir 里对应文件重跑。"
    $suiteOk = (Test-Suite (Join-Path $Root '鉴真模型')) -or (Test-Suite (Join-Path $Root '鉴真模型'))
    if ($suiteOk) { Say '上游套件已就位' 'ok' } else { Say '解压完仍找不到套件目录，请人工确认' 'warn' }
}

# ---------------------------------------------------------------- 5. 后端档案
Say '后端档案（端口 + 套件路径）' 'step'
$backends = Join-Path $Src 'tools\backends.py'
$profile = 'v21'
if (-not (Test-Suite (Join-Path $Root '鉴真模型'))) { $profile = 'v20' }
if (Test-Path $backends) {
    $null = Invoke-Exe $pyUpstream @($backends, 'use', $profile)
    $bat = Join-Path $Src 'configs\backend.bat'
    if (Test-Path $bat) { Say "configs\backend.bat 已生成（档案 $profile）" 'ok' }
    else { Say "backends.py use $profile 没生成 backend.bat（多半是套件路径不对）" 'warn' }
} else {
    Say "缺 $backends，跳过" 'warn'
}

# ---------------------------------------------------------------- 6. 自检
if (-not $NoSelfCheck) {
    Say '自检' 'step'
    $check = Join-Path $Root 'check_env.py'
    if (Test-Path $check) {
        $rc = Invoke-Exe $pyServer @($check)
        if ($rc -eq 0) { Say '自检通过' 'ok' }
        else { Say "自检有 FAIL 项（退出码 $rc），按上面提示补" 'warn' }
    } else {
        Say '缺 check_env.py，跳过自检' 'warn'
    }
}

# ---------------------------------------------------------------- 7. 收尾
Say '下一步' 'step'
Write-Host '   双击 04-一键启动.bat     （起服务 + 起客户端）' -ForegroundColor White
Write-Host '   双击 07-查看状态.bat     （看端口/日志）' -ForegroundColor White
Write-Host '   双击 06-停止服务.bat     （全部停掉）' -ForegroundColor White
Write-Host ''
Write-Host '   首次在会议里用：客户端界面里先点"同意"，再共享屏幕/开会议。' -ForegroundColor DarkGray
Write-Host '   secrets.bat 里是本地随机 key，只在你自己机器内部用；别提交到 git。' -ForegroundColor DarkGray
exit 0
