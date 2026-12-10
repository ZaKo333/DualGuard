<#
.SYNOPSIS
    查看并设置 Windows 默认播放设备（扬声器 / 耳机）。

.DESCRIPTION
    为什么需要它：本项目的桌宠用"系统回环"抓声音，抓的是**默认播放设备**输出。
    如果默认设备停在一个不出声的虚拟设备（Steam Streaming Speakers、虚拟声卡、
    未插入的 HDMI 等），回环里永远是静音，桌宠会一直判"不在会议"，鉴真也就永远不会被唤起。

    三个角色一起设（console / multimedia / communications）：
    腾讯会议、QQ、微信这类语音软件读的是 communications 角色，只改"默认设备"不够。

.PARAMETER List
    只列出当前所有正在使用的播放设备，以及它们是否默认、此刻是否有声音。不改任何东西。

.PARAMETER Name
    把名字里包含这段文字的播放设备设成默认。例：-Name "Realtek"、-Name "耳机"。

.PARAMETER PlayTest
    播一段 1.6 秒提示音，同时打印每个设备的峰值，用来确认"默认设备是不是真的在出声"。

.EXAMPLE
    .\set_default_audio.ps1 -List

.EXAMPLE
    .\set_default_audio.ps1 -Name "Realtek" -PlayTest

.NOTES
    改的是系统设置，随时可以在「设置 → 系统 → 声音」里改回来。
    本脚本不写注册表、不装驱动，只调 Windows 公开的 IPolicyConfig 接口。
#>
[CmdletBinding(DefaultParameterSetName = 'List')]
param(
    [Parameter(ParameterSetName = 'List')][switch]$List,
    [Parameter(ParameterSetName = 'Set', Mandatory = $true)][string]$Name,
    [Parameter(ParameterSetName = 'Set')][switch]$PlayTest,
    [Parameter(ParameterSetName = 'List')][switch]$ListWithTest,
    # 换到录音方向（麦克风）：桌宠在回环静音时会退回麦克风，那条退路用的是"默认录音设备"。
    [switch]$Capture
)

$flow = if ($Capture) { 1 } else { 0 }
$dirName = if ($Capture) { '录音' } else { '播放' }

$ErrorActionPreference = 'Stop'
# 不要动 [Console]::OutputEncoding：本文件是 UTF-8 BOM，PowerShell 会按控制台代码页自己转码。
# 手动设 936 反而会让"输出被管道接走"的场合变成乱码。

$cs = @'
using System;
using System.Runtime.InteropServices;

[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IMMDeviceEnumerator {
    int EnumAudioEndpoints(int dataFlow, int stateMask, out IMMDeviceCollection devices);
    int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice endpoint);
    int GetDevice(string id, out IMMDevice device);
}
[Guid("0BD7A1BE-7A1A-44DB-8397-CC5392387B5E"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IMMDeviceCollection {
    int GetCount(out int count);
    int Item(int index, out IMMDevice device);
}
[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IMMDevice {
    int Activate(ref Guid iid, int clsCtx, IntPtr activationParams,
                 [MarshalAs(UnmanagedType.IUnknown)] out object iface);
    int OpenPropertyStore(int access, out IPropertyStore props);
    int GetId([MarshalAs(UnmanagedType.LPWStr)] out string id);
    int GetState(out int state);
}
[Guid("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IPropertyStore {
    int GetCount(out int count);
    int GetAt(int index, out PROPERTYKEY key);
    int GetValue(ref PROPERTYKEY key, out PROPVARIANT value);
}
[StructLayout(LayoutKind.Sequential)]
public struct PROPERTYKEY { public Guid fmtid; public int pid; }
[StructLayout(LayoutKind.Sequential)]
public struct PROPVARIANT { public short vt; public short r1; public short r2; public short r3; public IntPtr p; public int p2; }
[Guid("C02216F6-8C67-4B5B-9D00-D008E73E0064"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IAudioMeterInformation { int GetPeakValue(out float peak); }
[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] public class MMDeviceEnumeratorComObject { }

[Guid("f8679f50-850a-41cf-9c72-430f290290c8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IPolicyConfig {
    int GetMixFormat(string id, IntPtr fmt);
    int GetDeviceFormat(string id, int def, IntPtr fmt);
    int ResetDeviceFormat(string id);
    int SetDeviceFormat(string id, IntPtr end, IntPtr mix);
    int GetProcessingPeriod(string id, int def, IntPtr a, IntPtr b);
    int SetProcessingPeriod(string id, IntPtr p);
    int GetShareMode(string id, IntPtr p);
    int SetShareMode(string id, IntPtr p);
    int GetPropertyValue(string id, IntPtr key, IntPtr v);
    int SetPropertyValue(string id, IntPtr key, IntPtr v);
    int SetDefaultEndpoint(string id, int role);
    int SetEndpointVisibility(string id, int visible);
}
[ComImport, Guid("870af99c-171d-4f9e-af0d-e63df40c2bc9")] public class PolicyConfigClient { }

public class AudioProbe {
    const int eRender = 0;
    const int DEVICE_STATE_ACTIVE = 1;
    static readonly Guid PKEY_FriendlyName_FMT = new Guid("a45c254e-df1c-4efd-8020-67d146a850e0");

    static IMMDeviceEnumerator Enumerator() {
        return (IMMDeviceEnumerator)(new MMDeviceEnumeratorComObject());
    }
    static string FriendlyName(IMMDevice d) {
        IPropertyStore ps;
        d.OpenPropertyStore(0, out ps);
        PROPERTYKEY k = new PROPERTYKEY();
        k.fmtid = PKEY_FriendlyName_FMT;
        k.pid = 14;
        PROPVARIANT v;
        ps.GetValue(ref k, out v);
        return Marshal.PtrToStringUni(v.p);
    }
    static object Activate(IMMDevice d, Guid iid) {
        object o;
        d.Activate(ref iid, 23, IntPtr.Zero, out o);
        return o;
    }
    static string DefaultsOf(IMMDeviceEnumerator en, string id, int flow) {
        string def = "";
        for (int r = 0; r <= 2; r++) {
            IMMDevice dd;
            if (en.GetDefaultAudioEndpoint(flow, r, out dd) != 0) continue;
            string did;
            dd.GetId(out did);
            if (did == id) def += (r == 0 ? "默认 " : r == 1 ? "多媒体 " : "通信 ");
        }
        return def.Trim();
    }

    /// 每个设备一行：编号 \t 名称 \t 峰值 \t 角色 \t id
    /// flow: 0=播放(eRender) 1=录音(eCapture)
    public static string ListPeaks(int flow = 0) {
        IMMDeviceEnumerator en = Enumerator();
        IMMDeviceCollection col;
        en.EnumAudioEndpoints(flow, DEVICE_STATE_ACTIVE, out col);
        int n;
        col.GetCount(out n);
        System.Text.StringBuilder sb = new System.Text.StringBuilder();
        for (int i = 0; i < n; i++) {
            IMMDevice d;
            col.Item(i, out d);
            string id;
            d.GetId(out id);
            float peak = -1f;
            float pv = -1f;
            try {
                object o = Activate(d, typeof(IAudioMeterInformation).GUID);
                if (((IAudioMeterInformation)o).GetPeakValue(out pv) == 0) peak = pv;
            } catch { }
            sb.Append(i).Append("\t").Append(FriendlyName(d)).Append("\t")
              .Append(peak.ToString("F4")).Append("\t").Append(DefaultsOf(en, id, flow))
              .Append("\t").Append(id).Append("\n");
        }
        return sb.ToString();
    }

    /// 按名字模糊匹配并设成默认（三个角色一起）。返回命中的设备名，找不到返回空串。
    public static string SetDefaultByName(string namePart, int flow = 0) {
        IMMDeviceEnumerator en = Enumerator();
        IMMDeviceCollection col;
        en.EnumAudioEndpoints(flow, DEVICE_STATE_ACTIVE, out col);
        int n;
        col.GetCount(out n);
        string hit = null;
        string hitName = "";
        for (int i = 0; i < n; i++) {
            IMMDevice d;
            col.Item(i, out d);
            string nm = FriendlyName(d);
            if (nm != null && nm.IndexOf(namePart, StringComparison.OrdinalIgnoreCase) >= 0) {
                d.GetId(out hit);
                hitName = nm;
                break;
            }
        }
        if (hit == null) return "";
        IPolicyConfig pc = (IPolicyConfig)(new PolicyConfigClient());
        for (int role = 0; role <= 2; role++) pc.SetDefaultEndpoint(hit, role);
        return hitName;
    }
}
'@

if (-not ('AudioProbe' -as [type])) {
    Add-Type -TypeDefinition $cs -Language CSharp
}

function Show-Devices([string]$title) {
    Write-Host ""
    Write-Host "== $title ==" -ForegroundColor Cyan
    $rows = [AudioProbe]::ListPeaks($flow) -split "`n" | Where-Object { $_ -match "`t" }
    foreach ($r in $rows) {
        $f = $r -split "`t"
        $peak = [double]$f[2]
        $flag = if ($f[3]) { "[$($f[3])]" } else { "" }
        $loud = if ($peak -gt 0.001) { "有声音" } else { "静音  " }
        Write-Host ("  {0}  {1}<{2}>  {3}  {4}" -f $peak.ToString("F4"), $f[1], $flag, $loud, "") -ForegroundColor $(if ($f[3]) { 'Green' } else { 'Gray' })
    }
}

function Invoke-ToneTest {
    $sr = 44100
    $sec = 1.6
    $n = [int]($sr * $sec)
    $ms = New-Object System.IO.MemoryStream
    $bw = New-Object System.IO.BinaryWriter($ms)
    $dataLen = $n * 2
    $bw.Write([Text.Encoding]::ASCII.GetBytes('RIFF'))
    $bw.Write([int](36 + $dataLen))
    $bw.Write([Text.Encoding]::ASCII.GetBytes('WAVEfmt '))
    $bw.Write([int]16); $bw.Write([int16]1); $bw.Write([int16]1)
    $bw.Write([int]$sr); $bw.Write([int]($sr * 2)); $bw.Write([int16]2); $bw.Write([int16]16)
    $bw.Write([Text.Encoding]::ASCII.GetBytes('data'))
    $bw.Write([int]$dataLen)
    for ($i = 0; $i -lt $n; $i++) {
        $e = [math]::Min(1.0, [math]::Min($i / ($sr * 0.05), ($n - $i) / ($sr * 0.05)))
        $bw.Write([int16](12000 * $e * [math]::Sin(2 * [math]::PI * 440 * $i / $sr)))
    }
    $bw.Flush()
    $wav = Join-Path $env:TEMP 'dg_audio_tone.wav'
    [System.IO.File]::WriteAllBytes($wav, $ms.ToArray())
    $ms.Dispose()

    Write-Host ""
    Write-Host "== 播放 1.6 秒提示音，看峰值落在哪个设备 ==" -ForegroundColor Cyan
    $player = New-Object System.Media.SoundPlayer($wav)
    $player.Play()
    for ($k = 1; $k -le 6; $k++) {
        Start-Sleep -Milliseconds 220
        foreach ($r in ([AudioProbe]::ListPeaks() -split "`n" | Where-Object { $_ -match "`t" })) {
            $f = $r -split "`t"
            if ([double]$f[2] -gt 0.001) {
                Write-Host ("   {0}  ← {1}  peak={2}" -f $f[1], $(if ($f[3]) { $f[3] } else { "非默认" }), $f[2]) -ForegroundColor Green
            }
        }
    }
    Start-Sleep -Milliseconds 700
    $player.Dispose()
    Remove-Item $wav -ErrorAction SilentlyContinue
    Write-Host "   （如果有声音的设备不是标着「默认」的那台，就用 -Name 把它设过去）" -ForegroundColor DarkGray
}

if ($PSCmdlet.ParameterSetName -eq 'List' -or $List -or $ListWithTest) {
    Show-Devices "当前正在使用的播放设备"
    if ($ListWithTest) { Invoke-ToneTest }
    Write-Host ""
    Write-Host "用法：" -ForegroundColor DarkGray
    Write-Host "  只查看          .\set_default_audio.ps1 -List" -ForegroundColor DarkGray
    Write-Host "  设默认（按名字） .\set_default_audio.ps1 -Name `"Realtek`"" -ForegroundColor DarkGray
    Write-Host "  设默认并试音     .\set_default_audio.ps1 -Name `"耳机`" -PlayTest" -ForegroundColor DarkGray
    Write-Host "  看录音设备       .\set_default_audio.ps1 -List -Capture" -ForegroundColor DarkGray
    Write-Host "  改录音设备       .\set_default_audio.ps1 -Name `"麦克风阵列`" -Capture" -ForegroundColor DarkGray
    exit 0
}

Show-Devices "改之前"
$hit = [AudioProbe]::SetDefaultByName($Name)
if (-not $hit) {
    Write-Host ""
    Write-Host "[FAIL] 没找到名字里包含「$Name」的播放设备。先用 -List 看看都有哪些。" -ForegroundColor Red
    exit 1
}
Write-Host ""
Write-Host "[OK] 默认播放设备已设为：$hit" -ForegroundColor Green
Show-Devices "改之后"
if ($PlayTest) { Invoke-ToneTest }
Write-Host ""
Write-Host "提示：桌宠的「监听中」依赖这个默认设备。改完在桌宠托盘里重开一次监听，或等它下一轮自动跟随。" -ForegroundColor DarkGray
exit 0
