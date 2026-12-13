<#
.SYNOPSIS
    把开发目录同步成"产品包"镜像（只留能演示、能装机的东西）。

.DESCRIPTION
    开发目录里有一半东西不该发给队友：测试视频、git 历史、内部对话记录、发版包、
    截图取证、缓存。手工 robocopy 很容易漏一项 —— 2026-12-09 实测就漏过一次，
    镜像从 5.4GB 涨到 22GB。

    默认 **只预演不落盘**（robocopy /L），确认无误再加 -Apply。

.PARAMETER Destination
    产品包目录，默认 D:\设置\项目\DualGuard-v1.0.0-win64
    命名规范：<产品名>-v<主>.<次>.<修订>-<平台>；改名只需改这一处默认值与仓库文档里的路径

.PARAMETER Apply
    真正执行。不加就是 dry-run，只打印"会拷哪些、会删哪些"。

.EXAMPLE
    .\tools\sync_product.ps1                 # 预演
    .\tools\sync_product.ps1 -Apply          # 执行
#>
[CmdletBinding()]
param(
    [string]$Source,
    [string]$Destination = 'D:\设置\项目\DualGuard-v1.0.0-win64',
    [switch]$Apply
)

$ErrorActionPreference = 'Stop'
# PS 5.1 用 -File 调用时，param 默认值里 $PSScriptRoot 取不到，挪到脚本体格算
# 注意要上跳两层：本脚本在 <项目根>\tools\ 下，只跳一层会得到 tools 自己，
# 那样 robocopy /MIR 的源就成了 tools\ —— 会把产品包镜像成只剩一个 tools 目录（灾难）。
if (-not $Source) { $Source = Split-Path -Parent (Split-Path -Parent $PSCommandPath) }
$Source = (Resolve-Path $Source).Path.TrimEnd('\')
$repoRoot = Split-Path -Parent (Split-Path -Parent $PSCommandPath)
if ($Source -ne $repoRoot) { throw "源目录必须是项目根（$repoRoot），当前是 $Source" }

# 这些目录不进产品包
$excludeDirs = @(
    '.git'
    '鉴真基线测试'          # 测试数据 5GB+，含视频与逐帧 CSV
    '协作记录'            # 内部协作记录、信箱
    '模型资源'            # 11GB 上游模型与数据集（asr / gen300 / sd-turbo…）；发行包只要 asr 三个文件，下面单独拷
    '_内部归档'
    '_qa'                   # 截图 / 录屏取证
    '.dsh-pilot'
    'release'               # 发版产物，走 GitHub Release
    '交付物'
    '__pycache__'
    'out'                   # 运行日志与临时导出
    '运行环境'              # 只存在于发布包：随包交付的 python311（约 750MB），源树里没有，不能被 /MIR 删掉
    '程序\build'
    '程序\dist\ShenYingGuard'   # 旧采集端界面，产品只留采集控制口
    # 注意：`界面\ui-shell\node_modules`（280MB）**不能排**，产品包里的 Electron 就在这里面，
    # 排除掉壳就起不来了（launch_all.py:410 与 ball_state_host.py:60 都指向它）。
    '界面\node_modules'
    '界面\desktop-pet'            # 548.9MB，11-23 起停用（36 号文档），全仓无代码引用
    '界面\ui-shell\dist'          # 267.9MB，12-07 打的包 resources\app 没有 web\，跑起来白屏
    '界面\web\_archive'           # 9 文件/0.8MB 前端旧稿；壳里 copy-web.js 也跳过它，进包只会让读者以为还有效
    '程序\out'                     # 520 文件/26MB 运行日志与临时导出（上面那条 'out' 只匹配仓库根下的 out）
    '设计与开发文档'          # 2026-12-10：开发文档（54 号剧本、检查单、接口文档…）不进发行版，只留开发树
    '程序\协作记录'   # 2026-12-10：空壳目录（真模型在根下 模型资源\asr），进包只会让人以为有东西
    'y'                      # 2026-12-10：历史遗留空目录
)

# 这些文件不进产品包
$excludeFiles = @(
    '*.log', '*.pid', '_merge.py', 'DualGuard.exe', '.gitignore',
    '*.bak', '*.bak_*',   # 改文件时留的备份（1号/2号 手工备份），不进发行版
    'backend.local.bat'   # 本机解释器路径，跟机器走；包内靠 运行环境\ 或首次 --bootstrap 生成

)

if (-not (Test-Path $Source)) { throw "源目录不存在：$Source" }
if (-not $Apply) {
    Write-Host "=== 预演（不加 -Apply 不落盘）===" -ForegroundColor Cyan
    Write-Host "源：$Source"
    Write-Host "目标：$Destination"
}

# 源侧与目标侧都要给：/XD 只按给出的绝对路径跳过，给源侧的路径对发布包里
# 独有的目录（如 运行环境）不成立 —— 2026-12-10 就是这样把随包解释器删空的。
$xd = $excludeDirs | ForEach-Object { Join-Path $Source $_; Join-Path $Destination $_ }
$xf = $excludeFiles

$roboArgs = @(
    $Source, $Destination,
    '/MIR',
    '/MT:8',
    '/NFL', '/NDL', '/NJH',
    '/XD'
) + $xd + @('/XF') + $xf

if (-not $Apply) { $roboArgs += '/L' }


Write-Host ""
& robocopy @roboArgs | Select-String -Pattern '^\s*(New Dir|New File|EXTRA|Older|\*EXTRA|\s+Files :|\s+Bytes :|\s+Dirs :)' | ForEach-Object { $_.Line }
$code = $LASTEXITCODE
Write-Host ""
Write-Host ("robocopy exit={0}（0/1/2/3 正常，≥8 才是失败）" -f $code)

if (-not $Apply) {
    Write-Host ""
    Write-Host "另外会单独带上桌宠的 ASR 三个文件（约 290MB）：" -ForegroundColor Cyan
    Write-Host "  模型资源\asr  ->  <产品包>\模型资源\asr"
    Write-Host "  （代码里 asr_sensevoice.py / mic_vad.py 硬写这个路径，不能改落点）"
    Write-Host ""
    Write-Host "确认无误后执行： .\tools\sync_product.ps1 -Apply" -ForegroundColor Yellow
    exit 0
}

# ASR 三个文件藏在 协作记录 里（整体被排除），但桌宠转写必须要，单独带过去。
# 落点不能改：server\core\asr_sensevoice.py:23 与 mic_vad.py:38 硬写 <项目根>\模型资源\asr
$asrSrc = Join-Path $Source '模型资源\asr'
if (Test-Path $asrSrc) {
    $asrDst = Join-Path $Destination '模型资源\asr'
    robocopy $asrSrc $asrDst /E /NFL /NDL /NJH /NJS | Out-Null
    Write-Host ("ASR 模型已带过去：{0}" -f $asrDst)
} else {
    Write-Host "[WARN] 找不到 ASR 模型，桌宠将无法转写（只能打关键词）" -ForegroundColor Yellow
}

# ---------------------------------------------------------------------------
# 收尾三件（2026-12-09 补）：
#   robocopy /XD 只是"跳过"，不会删除目标里已存在的同名目录 —— 所以产品包里
#   那份 191MB 的 程序\dist\ShenYingGuard 会一直留着，从产品包启动就会冒出
#   一个 PySide6 采集小窗。这里显式删掉，并核对两个 exe 的新旧。
# ---------------------------------------------------------------------------
$stale = Join-Path $Destination '程序\dist\ShenYingGuard'
if (Test-Path $stale) {
    $mb = [math]::Round((Get-ChildItem $stale -Recurse -File -Force -ErrorAction SilentlyContinue |
                         Measure-Object Length -Sum).Sum / 1MB, 1)
    Remove-Item $stale -Recurse -Force
    Write-Host ("[收尾] 已删产品包里的旧采集端 dist\ShenYingGuard（{0} MB）" -f $mb)
} else {
    Write-Host "[收尾] 产品包里没有 dist\ShenYingGuard（正常）"
}

# backend.local.bat 写的是**开发机**的解释器路径（conda 的绝对路径），换机器必错。
# 包里靠 运行环境\python311（launch_all.bundled_python() 优先），所以这份不该跟包走。
$localBat = Join-Path $Destination '程序\configs\backend.local.bat'
if (Test-Path $localBat) {
    Remove-Item $localBat -Force
    Write-Host "[收尾] 已删产品包里的 程序\configs\backend.local.bat（本机路径，包内用 运行环境）"
}

# 同样道理：这些在新排除表里，但产品包里已有的不会自己消失（robocopy /XD 只跳过不删）。
#   desktop-pet      548.9 MB —— 36 号文档写明 11-23 已停用（改用 桌宠），全仓无代码引用
#   ui-shell\dist    267.9 MB —— 12-07 打的 Electron 包，resources\app 里没有 web\，跑起来是白屏
#   web\_archive     0.8 MB   —— 前端旧稿，进包会让读者以为还有效
#   程序\out    26 MB    —— 运行日志与临时导出
#   设计与开发文档    3.9 MB   —— 开发文档不进发行版
#   程序\协作记录 / y / 交付物 —— 空壳、历史遗留、已停用的旧桌宠稿
foreach ($rel in @('界面\desktop-pet', '界面\ui-shell\dist',
                   '界面\web\_archive', '程序\out', '程序\build',
                   '设计与开发文档', '程序\协作记录', 'y', '交付物',
                   # 桌宠\03_成品 已停用：旧整壳自己起 uvicorn 抢 8000，源里已归档到 _内部归档；
                   # 这里仍清一遍防止老包残留。发行版里桌宠跑源码进程（mic_cue + ball_state_host）。
                   '桌宠\03_成品',
                   # 2026-12-10 改名：发行包里的旧名字必须清掉，否则新旧两套并存
                   '素材与源码', '前端整合V3', '悬浮球_定版', '鉴真模型2', '_对话与产物',
                   # 2026-12-11：程序 下面那个 _对话与产物 早就空了，发行版不需要
                   '程序\_对话与产物',
                   # 2026-12-11：包根的空壳/缓存目录（三方测试 P2-3）
                   'out', 'tools', '__pycache__',
                   # 2026-12-11：与产品无关的空壳/工具配置，发行版不要
                   '界面\.joycode',
                   '鉴真模型\RealHuman-Detection-Suite-v2.1\RealHuman-Detection-Suite\h5-realhuman\data',
                   '鉴真模型\RealHuman-Detection-Suite-v2.1\RealHuman-Detection-Suite\rh-ai-detector\data',
                   '鉴真模型\RealHuman-Detection-Suite-v2.1\RealHuman-Detection-Suite\rh-ai-detector\voice\tests')) {
    $path = Join-Path $Destination $rel
    if (Test-Path $path) {
        $mb = [math]::Round((Get-ChildItem $path -Recurse -File -Force -ErrorAction SilentlyContinue |
                             Measure-Object Length -Sum).Sum / 1MB, 1)
        Remove-Item $path -Recurse -Force
        Write-Host ("[收尾] 已删产品包里的 {0}（{1} MB）" -f $rel, $mb)
    }
}

# 模型瘦身（2号 P3-2，2026-12-11）：gend_feat.onnx 1.16GB 以前在包里带两份
#   程序\models\face\gend_feat.onnx        —— 源码布局（launcher 的 SHENYING_MODELS 指向这）
#   程序\dist\ShenYingServer\模型资源\... —— build_server 旧落点
# 现在 build_server 的落点改成 dist\ShenYingServer\models\face\（对齐 generated_scorer
# 的 exe 旁候选），包里**只留这一份**。下面把另两处删掉，省 2.3GB。
# 只在"保留的那份确实存在"时才删，避免 build 没跑就 sync 把模型删空。
$keepFeat = Join-Path $Destination '程序\dist\ShenYingServer\models\face\gend_feat.onnx'
if (Test-Path $keepFeat) {
    foreach ($rel in @('程序\models\face\gend_feat.onnx',
                       '程序\dist\ShenYingServer\模型资源\gend_feat.onnx')) {
        $dup = Join-Path $Destination $rel
        if (Test-Path $dup) {
            $mb = [math]::Round((Get-Item $dup).Length / 1MB, 1)
            Remove-Item $dup -Force
            Write-Host ("[收尾] 模型瘦身：已删重复的 {0}（{1} MB）" -f $rel, $mb)
        }
    }
} else {
    Write-Host "[WARN] 没找到 程序\dist\ShenYingServer\models\face\gend_feat.onnx —— 先跑程序\packaging\build_server.ps1 -WithGeneratedModel，本次不动模型" -ForegroundColor Yellow
}

# 测试夹具随包（P0-4）：程序\out 被 /XD 排除（运行日志不该进包），但 run_tests 的
# 三个夹具（face_ref.png / speech_real_16k.wav / speech_fake_16k.wav）在别人机器上
# 不存在会导致 9 个测试连带红/静默跳。run_tests ROOT=程序、读的是 程序\out，所以
# 删掉 程序\out 之后单独把三个夹具放回 程序\out；另在 dist\ShenYingServer\out 放一份
# （服务端目录自包含，2号 指定的位置）。以后加夹具在 $fixtureFiles 里追加即可。
$fixtureSrc = Join-Path $Source '程序\out'
$fixtureFiles = @('face_ref.png', 'speech_real_16k.wav', 'speech_fake_16k.wav')
foreach ($dstRel in @('程序\out', '程序\dist\ShenYingServer\out')) {
    $dstDir = Join-Path $Destination $dstRel
    New-Item -ItemType Directory -Force -Path $dstDir | Out-Null
    foreach ($f in $fixtureFiles) {
        $src = Join-Path $fixtureSrc $f
        if (Test-Path $src) {
            Copy-Item -LiteralPath $src -Destination (Join-Path $dstDir $f) -Force
        } else {
            Write-Host "[收尾][WARN] 缺测试夹具 {0}（包内测试会缺夹具）" -f $src -ForegroundColor Yellow
        }
    }
}
Write-Host "[收尾] 测试夹具已随包（程序\out + 程序\dist\ShenYingServer\out）"

# 文件级的排除项同理：/XF 只跳过，包里的旧副本要显式删掉
Get-ChildItem $Destination -Force -File -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -like '*.bak' -or $_.Name -like '*.bak_*' } |
    ForEach-Object { Remove-Item $_.FullName -Force; Write-Host ("[收尾] 已删产品包里的备份文件 {0}" -f $_.Name) }

foreach ($rel in @('.gitignore', '_merge.py')) {
    $path = Join-Path $Destination $rel
    if (Test-Path $path) {
        Remove-Item $path -Force
        Write-Host ("[收尾] 已删产品包里的文件 {0}" -f $rel)
    }
}

foreach ($rel in @('程序\dist\DualGuard.exe', '程序\dist\ShenYingServer\ShenYingServer.exe')) {
    $s = Join-Path $Source $rel
    $d = Join-Path $Destination $rel
    if ((Test-Path $s) -and (Test-Path $d)) {
        $ts = (Get-Item $s).LastWriteTime
        $td = (Get-Item $d).LastWriteTime
        $flag = if ($td -ge $ts) { 'OK' } else { '旧！' }
        Write-Host ("[收尾] {0,-46} 源 {1:HH:mm} / 包 {2:HH:mm}  {3}" -f (Split-Path $rel -Leaf), $ts, $td, $flag)
    }
}

# 演示素材（2026-12-11）：让拿到包的测试同学开箱就能演一遍。
#   素材源在开发树的测试集 / _qa 里，不进 git；缺哪个就 WARN，不影响主流程。
$demoDst = Join-Path $Destination '演示素材'
New-Item -ItemType Directory -Force -Path $demoDst | Out-Null
$demoMap = [ordered]@{
    'AF_p02_to_p01.mp4'   = Join-Path $Source '鉴真基线测试\视频\AI视频\AI视频\A_换女生\AF_p02_to_p01.mp4'
    # 换脸组（2026-12-13 主人选定）：A_换脸/A_换女生=只换脸（人脸轴报红），FF_换脸换声=双轴报红。
    # 放在映射里才不会在下次 -Apply 时被镜像清掉。
    'A_p01_to_p02.mp4'    = Join-Path $Source '鉴真基线测试\视频\AI视频\AI视频\A_换脸\A_p01_to_p02.mp4'
    'A_p01_to_p06.mp4'    = Join-Path $Source '鉴真基线测试\视频\AI视频\AI视频\A_换脸\A_p01_to_p06.mp4'
    'A_p02_to_p01.mp4'    = Join-Path $Source '鉴真基线测试\视频\AI视频\AI视频\A_换脸\A_p02_to_p01.mp4'
    'A_p02_to_p06.mp4'    = Join-Path $Source '鉴真基线测试\视频\AI视频\AI视频\A_换脸\A_p02_to_p06.mp4'
    'A_p03_to_p01.mp4'    = Join-Path $Source '鉴真基线测试\视频\AI视频\AI视频\A_换脸\A_p03_to_p01.mp4'
    'AF_p06_to_p01.mp4'   = Join-Path $Source '鉴真基线测试\视频\AI视频\AI视频\A_换女生\AF_p06_to_p01.mp4'
    'AF_p02_to_p07.mp4'   = Join-Path $Source '鉴真基线测试\视频\AI视频\AI视频\A_换女生\AF_p02_to_p07.mp4'
    'FF_p02_on_p01_voicep02_seg1.mp4' = Join-Path $Source '鉴真基线测试\视频\AI视频\AI视频\FF_换脸换声\FF_p02_on_p01_voicep02_seg1.mp4'
    'FF_p02_on_p01_voicep02_seg2.mp4' = Join-Path $Source '鉴真基线测试\视频\AI视频\AI视频\FF_换脸换声\FF_p02_on_p01_voicep02_seg2.mp4'
    'FF_p06_on_p01_voicep06_seg1.mp4' = Join-Path $Source '鉴真基线测试\视频\AI视频\AI视频\FF_换脸换声\FF_p06_on_p01_voicep06_seg1.mp4'
    'FF_p06_on_p01_voicep06_seg2.mp4' = Join-Path $Source '鉴真基线测试\视频\AI视频\AI视频\FF_换脸换声\FF_p06_on_p01_voicep06_seg2.mp4'
    '合成声-领导转账.wav'  = Join-Path $Source '_qa\demo\合成声-领导转账.wav'
    '真人-正常.wav'        = Join-Path $Source '_qa\demo\真人-正常.wav'
    '真人话术.wav'         = Join-Path $Source '_qa\demo\真人话术.wav'
    '真人-诈骗原声-26s.wav' = Join-Path $Source '_qa\demo\真人-诈骗原声-26s.wav'
}
foreach ($k in $demoMap.Keys) {
    $srcFile = $demoMap[$k]
    if (Test-Path $srcFile) {
        Copy-Item $srcFile (Join-Path $demoDst $k) -Force
    } else {
        Write-Host ("[演示素材][WARN] 缺 {0}（{1}）" -f $k, $srcFile) -ForegroundColor Yellow
    }
}
Write-Host ("[收尾] 演示素材已随包（{0} 个文件，{1} MB）" -f `
    (Get-ChildItem $demoDst -File | Measure-Object).Count, `
    [math]::Round((Get-ChildItem $demoDst -File | Measure-Object Length -Sum).Sum / 1MB, 1))

# 启动器不进 robocopy（$excludeFiles 里排了 *DualGuard.exe*），但它恰恰是用户双击的那个：
# 不显式拷过去，包里就会留上一版的旧启动器——2026-12-10 踩过（包根 exe 还是改名前的
# 13:48 版本，它还按 `素材与源码` 找同级目录，于是 --check 满屏"模型缺"）。
$launcherSrc = Join-Path $Source '程序\dist\DualGuard.exe'
if (Test-Path $launcherSrc) {
    Copy-Item -LiteralPath $launcherSrc -Destination (Join-Path $Destination 'DualGuard.exe') -Force
    $h = (Get-FileHash $launcherSrc -Algorithm SHA256).Hash.Substring(0, 12)
    Write-Host ("[收尾] 启动器已按源码覆盖包根 DualGuard.exe（{0}，sha256 {1}）" -f (Get-Item $launcherSrc).LastWriteTime.ToString('HH:mm'), $h) -ForegroundColor Cyan
} else {
    Write-Host "[收尾][WARN] 源里没有 程序\dist\DualGuard.exe，包根启动器可能是旧的" -ForegroundColor Yellow
}

# 壳里的页面必须等于源码（ui-shell\web 由 copy-web.js 从 界面\web 拷过来）
$copyWeb = Join-Path $Destination '界面\ui-shell\tools\copy-web.js'
if (Test-Path $copyWeb) {
    Push-Location (Join-Path $Destination '界面\ui-shell')
    try {
        $out = & node tools\copy-web.js 2>&1 | Select-Object -Last 1
        Write-Host ("[收尾] copy-web: {0}" -f $out)
    } catch {
        Write-Host "[收尾][WARN] copy-web 失败：壳里的页面可能落后于源码" -ForegroundColor Yellow
    } finally { Pop-Location }
} else {
    Write-Host "[收尾][WARN] 找不到 copy-web.js，壳里页面可能落后" -ForegroundColor Yellow
}

# 落盘后核对体积与关键件
# 包里 程序\out 的历史日志 + secrets.bat 的开发机路径（第四轮 P2-6 / P2-1）
# 必须放在 robocopy 与 copy-web 之后：早于 robocopy 会被随后的覆盖冲掉（第一次就写早了）。
# 日志里是开发机绝对路径（D:\设置\项目\...），排障的人会被带偏；smoke_local.py 也会读旧 svc_ours.log。
$packPy = Join-Path $Destination '运行环境\python311\python.exe'
$packClean = Join-Path $Destination '程序\tools\pack_clean.py'
if ((Test-Path $packPy) -and (Test-Path $packClean)) {
    Push-Location $Destination
    try { & $packPy $packClean } finally { Pop-Location }
} else {
    Write-Host '[收尾][WARN] 缺 运行环境\python311 或 pack_clean.py，包里历史日志没清' -ForegroundColor Yellow
}

$sizeGB = (Get-ChildItem $Destination -Recurse -File -Force -ErrorAction SilentlyContinue |
           Measure-Object Length -Sum).Sum / 1GB
Write-Host ("产品包体积：{0:N2} GB" -f $sizeGB)
foreach ($probe in @(
    'DualGuard.exe',
    '02-一键启动.bat',
    '使用说明.txt',
    '运行环境\python311\python.exe',
    '程序\dist\ShenYingServer\ShenYingServer.exe',
    '程序\models\yunet.onnx',
    '界面\ui-shell\web\index.html',
    '鉴真模型\RealHuman-Detection-Suite-v2.1\RealHuman-Detection-Suite\rh-ai-detector\models\vision\gend.onnx'
)) {
    $p = Join-Path $Destination $probe
    Write-Host ("  {0,-78} {1}" -f $probe, $(if (Test-Path $p) { 'OK' } else { '缺' }))
}
Write-Host ""
Write-Host "下一步：cd `"$Destination`" 然后跑 .\DualGuard.exe --check" -ForegroundColor Green
exit 0
