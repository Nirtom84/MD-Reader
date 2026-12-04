#requires -Version 7.2
<#
.SYNOPSIS
    Builds the pieces of MD Reader that are not plain script: the icon, the launcher and a small helper DLL.
.DESCRIPTION
    Uses only what Windows already has - the C# compiler that ships with .NET Framework 4.8.
      app\mdreader.ico          window / taskbar / Explorer icon
      MDReader.exe              launcher: starts MDReader.ps1 with no console window
      lib\MDReader.Native.dll   dark title bar, own taskbar group, "file types changed" notification
    Re-run after editing anything under src\. Nothing here needs admin rights.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $csc)) { throw "C# compiler not found at $csc" }

# ---------------------------------------------------------------- icon

Add-Type -AssemblyName System.Drawing

function New-MarkBitmap {
    param([int]$Size)
    $bmp = [System.Drawing.Bitmap]::new($Size, $Size, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
    $g.Clear([System.Drawing.Color]::Transparent)

    # Rounded blue tile
    $pad = [single]($Size * 0.04)
    $side = [single]($Size - 2 * $pad)
    $d = [single]($Size * 0.42)
    $tile = [System.Drawing.Drawing2D.GraphicsPath]::new()
    $tile.AddArc($pad, $pad, $d, $d, 180, 90)
    $tile.AddArc($pad + $side - $d, $pad, $d, $d, 270, 90)
    $tile.AddArc($pad + $side - $d, $pad + $side - $d, $d, $d, 0, 90)
    $tile.AddArc($pad, $pad + $side - $d, $d, $d, 90, 90)
    $tile.CloseFigure()
    $brush = [System.Drawing.Drawing2D.LinearGradientBrush]::new(
        [System.Drawing.PointF]::new(0, 0), [System.Drawing.PointF]::new(0, $Size),
        [System.Drawing.ColorTranslator]::FromHtml('#3b7cf0'), [System.Drawing.ColorTranslator]::FromHtml('#1f4fc4'))
    $g.FillPath($brush, $tile)

    # "M" and a down arrow - the usual markdown mark
    $pen = [System.Drawing.Pen]::new([System.Drawing.Color]::White, [single][Math]::Max(1.6, $Size * 0.085))
    $pen.StartCap = $pen.EndCap = [System.Drawing.Drawing2D.LineCap]::Round
    $pen.LineJoin = [System.Drawing.Drawing2D.LineJoin]::Round
    $pt = { param($x, $y) [System.Drawing.PointF]::new([single]($x * $Size), [single]($y * $Size)) }
    $g.DrawLines($pen, [System.Drawing.PointF[]]@((& $pt 0.19 0.67), (& $pt 0.19 0.34), (& $pt 0.33 0.52), (& $pt 0.47 0.34), (& $pt 0.47 0.67)))
    $g.DrawLine($pen, (& $pt 0.70 0.33), (& $pt 0.70 0.65))
    $g.DrawLines($pen, [System.Drawing.PointF[]]@((& $pt 0.585 0.535), (& $pt 0.70 0.67), (& $pt 0.815 0.535)))

    $pen.Dispose(); $brush.Dispose(); $tile.Dispose(); $g.Dispose()
    $bmp
}

function Get-IconImageBytes {
    param([System.Drawing.Bitmap]$Bitmap)
    $size = $Bitmap.Width
    if ($size -ge 256) {
        $ms = [IO.MemoryStream]::new()
        $Bitmap.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png)
        return , $ms.ToArray()
    }
    # Classic 32-bit DIB entry: header, bottom-up BGRA rows, then an (empty) 1-bit mask.
    $rect = [System.Drawing.Rectangle]::new(0, 0, $size, $size)
    $data = $Bitmap.LockBits($rect, [System.Drawing.Imaging.ImageLockMode]::ReadOnly, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
    $pixels = [byte[]]::new($size * $size * 4)
    [System.Runtime.InteropServices.Marshal]::Copy($data.Scan0, $pixels, 0, $pixels.Length)
    $Bitmap.UnlockBits($data)
    $ms = [IO.MemoryStream]::new()
    $w = [IO.BinaryWriter]::new($ms)
    $w.Write([int]40); $w.Write([int]$size); $w.Write([int]($size * 2)); $w.Write([int16]1); $w.Write([int16]32)
    $w.Write([int]0); $w.Write([int]($size * $size * 4)); $w.Write([int]0); $w.Write([int]0); $w.Write([int]0); $w.Write([int]0)
    for ($y = $size - 1; $y -ge 0; $y--) { $w.Write($pixels, $y * $size * 4, $size * 4) }
    $maskRow = [byte[]]::new([int]([Math]::Ceiling($size / 32.0) * 4))
    for ($y = 0; $y -lt $size; $y++) { $w.Write($maskRow) }
    $w.Flush()
    , $ms.ToArray()
}

$icoPath = Join-Path $root 'app\mdreader.ico'
$sizes = 16, 20, 24, 32, 40, 48, 64, 256
$images = foreach ($s in $sizes) { $b = New-MarkBitmap $s; , (Get-IconImageBytes $b); $b.Dispose() }
$ms = [IO.MemoryStream]::new()
$w = [IO.BinaryWriter]::new($ms)
$w.Write([int16]0); $w.Write([int16]1); $w.Write([int16]$sizes.Count)
$offset = 6 + 16 * $sizes.Count
for ($i = 0; $i -lt $sizes.Count; $i++) {
    $dim = if ($sizes[$i] -ge 256) { 0 } else { $sizes[$i] }
    $w.Write([byte]$dim); $w.Write([byte]$dim); $w.Write([byte]0); $w.Write([byte]0)
    $w.Write([int16]1); $w.Write([int16]32); $w.Write([int]$images[$i].Length); $w.Write([int]$offset)
    $offset += $images[$i].Length
}
foreach ($img in $images) { $w.Write($img) }
$w.Flush()
[IO.File]::WriteAllBytes($icoPath, $ms.ToArray())
"icon      $icoPath"

# ---------------------------------------------------------------- compile

function Invoke-Csc {
    param([string[]]$Arguments)
    $out = & $csc /nologo /optimize+ /warn:4 @Arguments 2>&1
    if ($LASTEXITCODE -ne 0) { throw "csc failed:`n$($out -join "`n")" }
    if ($out) { $out | ForEach-Object { "  $_" } }
}

$exe = Join-Path $root 'MDReader.exe'
Invoke-Csc @('/target:winexe', '/platform:anycpu', "/out:$exe", "/win32icon:$icoPath", '/r:System.Windows.Forms.dll', (Join-Path $root 'src\Launcher.cs'))
"launcher  $exe"

$null = New-Item -ItemType Directory -Force -Path (Join-Path $root 'lib')
$dll = Join-Path $root 'lib\MDReader.Native.dll'
Invoke-Csc @('/target:library', "/out:$dll", (Join-Path $root 'src\Native.cs'))
"helper    $dll"
