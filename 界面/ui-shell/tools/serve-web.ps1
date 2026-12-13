# 兜底静态服务：不依赖 Python / Node，只用 Windows 自带的 PowerShell。
# 用法: powershell -NoProfile -ExecutionPolicy Bypass -File serve-web.ps1 -Root "界面\web" -Port 8099
param(
  [Parameter(Mandatory=$true)][string]$Root,
  [int]$Port = 8099
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path $Root).Path
$mime = @{
  '.html'='text/html; charset=utf-8'; '.htm'='text/html; charset=utf-8';
  '.css'='text/css; charset=utf-8';  '.js'='application/javascript; charset=utf-8';
  '.mjs'='application/javascript; charset=utf-8';
  '.json'='application/json; charset=utf-8'; '.svg'='image/svg+xml';
  '.png'='image/png'; '.jpg'='image/jpeg'; '.jpeg'='image/jpeg'; '.gif'='image/gif';
  '.webp'='image/webp'; '.ico'='image/x-icon'; '.woff'='font/woff'; '.woff2'='font/woff2';
  '.ttf'='font/ttf'; '.map'='application/json'; '.txt'='text/plain; charset=utf-8'
}
$listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $Port)
$listener.Start()
Write-Host "[serve-web] http://127.0.0.1:$Port/  ->  $root"

while ($true) {
  $client = $listener.AcceptTcpClient()
  try {
    $client.ReceiveTimeout = 5000
    $stream = $client.GetStream()
    $reader = New-Object System.IO.StreamReader($stream, [System.Text.Encoding]::ASCII, $false, 8192, $true)
    $line = $reader.ReadLine()
    if (-not $line) { continue }
    while (($h = $reader.ReadLine()) -ne $null -and $h -ne '') { }   # 吃掉请求头
    $parts = $line -split ' '
    $raw = if ($parts.Length -ge 2) { $parts[1] } else { '/' }
    $path = [System.Uri]::UnescapeDataString(($raw -split '\?')[0])
    if ($path -eq '/' -or $path -eq '') { $path = '/index.html' }
    $full = [System.IO.Path]::GetFullPath((Join-Path $root ($path -replace '/', '\')))
    $status = '200 OK'; $bytes = $null; $ctype = 'application/octet-stream'
    if (-not $full.StartsWith($root, [StringComparison]::OrdinalIgnoreCase)) {
      $status = '403 Forbidden'; $bytes = [System.Text.Encoding]::UTF8.GetBytes('403')
      $ctype = 'text/plain; charset=utf-8'
    } elseif (Test-Path -LiteralPath $full -PathType Leaf) {
      $bytes = [System.IO.File]::ReadAllBytes($full)
      $ext = [System.IO.Path]::GetExtension($full).ToLower()
      if ($mime.ContainsKey($ext)) { $ctype = $mime[$ext] }
    } else {
      $status = '404 Not Found'; $bytes = [System.Text.Encoding]::UTF8.GetBytes('404 ' + $path)
      $ctype = 'text/plain; charset=utf-8'
    }
    $head = "HTTP/1.1 $status`r`nContent-Type: $ctype`r`nContent-Length: $($bytes.Length)`r`nCache-Control: no-store`r`nConnection: close`r`n`r`n"
    $hb = [System.Text.Encoding]::ASCII.GetBytes($head)
    $stream.Write($hb, 0, $hb.Length)
    $stream.Write($bytes, 0, $bytes.Length)
    $stream.Flush()
  } catch {
    # 单个连接出错不该拖垮服务
  } finally {
    $client.Close()
  }
}