#requires -Version 7.2
<#
.SYNOPSIS
    MD Reader - a standalone window for reading markdown files.
.DESCRIPTION
    Converts markdown with the Markdig engine that ships with PowerShell 7 and shows it in a
    WebView2 window (app\viewer.html). Nothing listens on the network: the page and this script
    talk only through WebView2 messages, and the two host names below never leave this process.
.EXAMPLE
    pwsh -NoProfile -File MDReader.ps1 C:\notes\readme.md
.EXAMPLE
    pwsh -NoProfile -File MDReader.ps1 C:\notes        # browse a folder
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)][string]$Path,
    # Enables DevTools (F12) and the full right-click menu.
    [switch]$Dev,
    # Test hooks: render, optionally run a JS file, write result.json + shot.png here, then exit.
    [string]$TestOut,
    [string]$TestScript,
    [int]$TestDelayMs = 900
)

$ErrorActionPreference = 'Stop'

$script:Version      = '1.1.0'
$script:AppDir       = Join-Path $PSScriptRoot 'app'
$script:LibDir       = Join-Path $PSScriptRoot 'lib'
$script:DataDir      = Join-Path $env:LOCALAPPDATA 'MDReader'
$script:LogFile      = Join-Path $script:DataDir 'mdreader.log'
$script:SettingsFile = Join-Path $script:DataDir 'settings.json'
$script:AppHost      = 'mdreader.example'   # serves app\ (the viewer page itself)
$script:FileHost     = 'mdfile.example'     # serves images that sit next to the open document
$script:Core         = $null
$script:Current      = $null                # @{ Path; Stamp; Missing }
$script:ListDir      = $null
$script:ListStamp    = 0
$script:PendingStamp = $null
$script:TestStarted  = $false
$script:StartPath    = $null
$script:MaxFileBytes = 8MB
$cmp = [System.StringComparer]::OrdinalIgnoreCase
$script:OpenedPaths  = [System.Collections.Generic.HashSet[string]]::new($cmp)
$script:MarkdownExts = [System.Collections.Generic.HashSet[string]]::new([string[]]('.md', '.markdown', '.mdown', '.mkd', '.mdwn', '.mdx'), $cmp)
# Other text files open as a highlighted code view instead of being parsed as markdown.
$script:CodeExts = @{
    '.txt' = ''; '.text' = ''; '.log' = ''; '.csv' = ''
    '.ps1' = 'powershell'; '.psm1' = 'powershell'; '.psd1' = 'powershell'
    '.bat' = 'batch'; '.cmd' = 'batch'; '.sh' = 'bash'
    '.json' = 'json'; '.yml' = 'yaml'; '.yaml' = 'yaml'; '.xml' = 'xml'; '.config' = 'xml'; '.html' = 'xml'; '.htm' = 'xml'
    '.ini' = 'ini'; '.toml' = 'ini'; '.conf' = 'ini'; '.cfg' = 'ini'; '.reg' = 'ini'
    '.py' = 'python'; '.js' = 'javascript'; '.ts' = 'javascript'; '.cs' = 'csharp'; '.sql' = 'sql'; '.css' = 'css'
}
$script:AppFiles = @{
    'viewer.html' = 'text/html; charset=utf-8'
    'viewer.css'  = 'text/css; charset=utf-8'
    'viewer.js'   = 'text/javascript; charset=utf-8'
    'theme.js'    = 'text/javascript; charset=utf-8'
}
$script:ImageTypes = @{
    '.png' = 'image/png'; '.jpg' = 'image/jpeg'; '.jpeg' = 'image/jpeg'; '.gif' = 'image/gif'; '.webp' = 'image/webp'
    '.svg' = 'image/svg+xml'; '.bmp' = 'image/bmp'; '.ico' = 'image/x-icon'; '.avif' = 'image/avif'
}
# The page may run only its own scripts and styles. Markdown can carry raw HTML, so this is the
# backstop behind the sanitizer in viewer.js: injected scripts and inline handlers never execute.
$script:Csp = "default-src 'none'; script-src https://$($script:AppHost); style-src https://$($script:AppHost); " +
              "img-src https://$($script:FileHost) https: data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"

# ---------------------------------------------------------------- utilities

function Write-Log {
    param([string]$Message)
    try {
        $line = '{0:yyyy-MM-dd HH:mm:ss}  {1}{2}' -f (Get-Date), $Message, [Environment]::NewLine
        [IO.File]::AppendAllText($script:LogFile, $line)
    } catch { }
}

function Read-Settings {
    $s = @{ theme = 'auto'; editor = ''; recent = @(); window = $null }
    if ([IO.File]::Exists($script:SettingsFile)) {
        try {
            $j = Get-Content -LiteralPath $script:SettingsFile -Raw | ConvertFrom-Json -AsHashtable
            foreach ($k in @($j.Keys)) { $s[$k] = $j[$k] }
        } catch { Write-Log "settings unreadable: $_" }
    }
    $s
}

function Save-Settings {
    try {
        ConvertTo-Json -InputObject $script:Settings -Depth 5 | Set-Content -LiteralPath $script:SettingsFile -Encoding utf8
    } catch { Write-Log "settings not saved: $_" }
}

function Add-Recent {
    param([string]$FilePath)
    # Re-read first so several open windows do not overwrite each other's history.
    $onDisk = (Read-Settings).recent
    $list = @($FilePath) + @($onDisk | Where-Object { $_ -and $_ -ne $FilePath })
    $script:Settings.recent = @($list | Select-Object -First 12)
    Save-Settings
}

function Get-EffectiveTheme {
    $t = [string]$script:Settings.theme
    if ($t -in 'light', 'sepia', 'dark', 'matrix') { return $t }
    try {
        $v = Get-ItemPropertyValue -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize' -Name AppsUseLightTheme
        if ($v -eq 0) { return 'dark' }
    } catch { }
    'light'
}

function Set-WindowTheme {
    $theme = Get-EffectiveTheme
    $hex = switch ($theme) { 'dark' { '#16181d' } 'matrix' { '#010402' } 'sepia' { '#f8f1e3' } default { '#ffffff' } }
    try { $script:WebView.DefaultBackgroundColor = [System.Drawing.ColorTranslator]::FromHtml($hex) } catch { }
    if ($script:HasNative) {
        try { [MDReader.Native]::SetDarkTitleBar($script:Form.Handle, ($theme -in 'dark', 'matrix')) } catch { }
    }
}

function Get-Editor {
    $custom = [string]$script:Settings.editor
    if ($custom -and [IO.File]::Exists($custom)) { return $custom }
    foreach ($p in "$env:ProgramFiles\Notepad++\notepad++.exe", "${env:ProgramFiles(x86)}\Notepad++\notepad++.exe") {
        if ($p -and [IO.File]::Exists($p)) { return $p }
    }
    Join-Path $env:WINDIR 'System32\notepad.exe'
}

function Test-DevicePath {
    param([string]$Path)
    if (-not $Path) { return $false }
    # Matches \\.\..., \\?\..., //./..., //?/... and mixed-slash variants (including \\?\UNC\...).
    $Path -match '\A[/\\]{2}[.?](?:[/\\]|\z)'
}

function Test-ReservedDeviceName {
    param([string]$Path)
    if (-not $Path) { return $false }
    $name = [IO.Path]::GetFileName($Path)
    if (-not $name) { return $false }
    $name -match '\A(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[0-9\u00B9\u00B2\u00B3]|LPT[0-9\u00B9\u00B2\u00B3]) *(?:\.|\z)'
}

function Get-UncRoot {
    param([string]$Path)
    if (-not $Path) { return $null }
    if ($Path -match '\A[/\\]{2}[.?][/\\]UNC[/\\]([^/\\]+)[/\\]([^/\\]+)(?:[/\\]|\z)') {
        return ('{0}\{1}' -f $Matches[1], $Matches[2]).ToLowerInvariant()
    }
    if ($Path -match '\A[/\\]{2}([^/\\.?][^/\\]*)[/\\]([^/\\]+)(?:[/\\]|\z)') {
        return ('{0}\{1}' -f $Matches[1], $Matches[2]).ToLowerInvariant()
    }
    $null
}

function Test-DocumentPathAllowed {
    param([string]$Path)
    if (-not $Path) { return $false }
    if (Test-DevicePath $Path) { return $false }
    if ($Path -match '\A[/\\]{2}') {
        $targetRoot = Get-UncRoot $Path
        if (-not $targetRoot -or -not $script:Current) { return $false }
        $docRoot = Get-UncRoot $script:Current.Path
        return ($null -ne $docRoot) -and ($targetRoot -eq $docRoot)
    }
    $true
}

function Read-RegularFileBytes {
    param([string]$FilePath, [long]$MaxBytes = $script:MaxFileBytes)
    if (-not $FilePath -or (Test-DevicePath $FilePath) -or (Test-ReservedDeviceName $FilePath)) { return $null }
    if (-not [IO.File]::Exists($FilePath)) { return $null }
    $fi = [IO.FileInfo]::new($FilePath)
    if (($fi.Attributes -band ([IO.FileAttributes]::Directory -bor [IO.FileAttributes]::Device)) -ne 0) { return $null }
    if ($fi.Length -gt $MaxBytes) { return $null }
    # Shared read so a file that is being written (or is open in an editor) still loads.
    $fs = [IO.FileStream]::new($FilePath, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]'ReadWrite, Delete')
    try {
        if (-not $fs.CanSeek -or $fs.Length -gt $MaxBytes) { return $null }
        $ms = [IO.MemoryStream]::new([Math]::Max(0, [int]$fs.Length))
        $buf = [byte[]]::new(65536)
        $total = [long]0
        while (($n = $fs.Read($buf, 0, $buf.Length)) -gt 0) {
            $total += $n
            if ($total -gt $MaxBytes) { return $null }
            $ms.Write($buf, 0, $n)
        }
        return ,$ms.ToArray()
    } finally { $fs.Dispose() }
}

function Read-TextFile {
    param([string]$FilePath)
    $bytes = Read-RegularFileBytes $FilePath $script:MaxFileBytes
    if ($null -eq $bytes) { throw [IO.IOException]::new("Cannot read regular file within size limit: $FilePath") }
    $reader = [IO.StreamReader]::new([IO.MemoryStream]::new($bytes), [Text.Encoding]::UTF8, $true)
    $text = $reader.ReadToEnd()
    if ($text.IndexOf([char]0xFFFD) -ge 0) {
        # Not valid UTF-8: most likely an old ANSI file.
        try { $text = [Text.Encoding]::GetEncoding(1252).GetString($bytes) } catch { }
    }
    $text
}

# Local path <-> https://mdfile.example/C:/dir/file  (UNC: /unc/server/share/dir/file)
function ConvertTo-FileUrl {
    param([string]$LocalPath, [switch]$AsDirectory)
    $p = $LocalPath
    $prefix = ''
    if ($p -match '\A[/\\]{2}[.?][/\\]UNC[/\\](.+)\z') { $prefix = 'unc/'; $p = $Matches[1] }
    elseif ($p.StartsWith('\\') -or $p.StartsWith('//')) { $prefix = 'unc/'; $p = $p.TrimStart([char[]]'\/') }
    $segs = foreach ($s in $p.Split([char[]]'\/', [StringSplitOptions]::RemoveEmptyEntries)) {
        if ($s -match '^[A-Za-z]:$') { $s } else { [Uri]::EscapeDataString($s) }
    }
    $url = "https://$($script:FileHost)/$prefix" + (@($segs) -join '/')
    if ($AsDirectory) { $url += '/' }
    $url
}

function ConvertFrom-FileUrl {
    param([string]$Url)
    try { $u = [Uri]$Url } catch { return $null }
    if ($u.Host -ne $script:FileHost) { return $null }
    $segs = @($u.AbsolutePath.Split('/', [StringSplitOptions]::RemoveEmptyEntries) | ForEach-Object { [Uri]::UnescapeDataString($_) })
    if ($segs.Count -eq 0) { return $null }
    for ($i = 0; $i -lt $segs.Count; $i++) {
        $s = $segs[$i]
        if ($s -eq '.' -or $s -eq '..' -or $s.IndexOfAny([char[]]'\/') -ge 0 -or $s.IndexOf([char]0) -ge 0) { return $null }
        if ($i -gt 0 -and $s.IndexOf(':') -ge 0) { return $null }
    }
    if ($segs[0] -eq 'unc') {
        if ($segs.Count -lt 3) { return $null }
        $p = '\\' + ($segs[1..($segs.Count - 1)] -join '\')
    } elseif ($segs[0] -match '\A[A-Za-z]:\z') {
        $p = $segs -join '\'
        if ($segs.Count -eq 1) { $p += '\' }
    } else { return $null }
    if (-not (Test-DocumentPathAllowed $p)) { return $null }
    try { $full = [IO.Path]::GetFullPath($p) } catch { return $null }
    if (-not (Test-DocumentPathAllowed $full)) { return $null }
    $full
}

function Send-Message {
    param([hashtable]$Message)
    if (-not $script:Core) { return }
    $script:Core.PostWebMessageAsJson((ConvertTo-Json -InputObject $Message -Depth 8 -Compress))
}

function Send-Notice {
    param([string]$Level, [string]$Text, [string]$RevealPath)
    Send-Message @{ type = 'notice'; level = $Level; text = $Text; path = $RevealPath }
}

function New-Response {
    param([byte[]]$Bytes, [int]$Status, [string]$Reason, [string]$Headers)
    $stream = if ($Bytes) { [IO.MemoryStream]::new($Bytes) } else { $null }
    $script:Core.Environment.CreateWebResourceResponse($stream, $Status, $Reason, $Headers)
}

# ---------------------------------------------------------------- markdown

function New-MarkdownPipeline {
    # GitHub-flavoured set. Deliberately no math, sub/superscript or "smart" extras: in sysadmin
    # notes a stray $ or ^ is far more likely to be literal than markup.
    $x = [Markdig.MarkdownExtensions]
    $b = [Markdig.MarkdownPipelineBuilder]::new()
    $null = $x::UseYamlFrontMatter($b)
    $null = $x::UsePipeTables($b, $null)
    $null = $x::UseEmphasisExtras($b, [Markdig.Extensions.EmphasisExtras.EmphasisExtraOptions]::Strikethrough)
    $null = $x::UseAutoIdentifiers($b, [Markdig.Extensions.AutoIdentifiers.AutoIdentifierOptions]::GitHub)
    $null = $x::UseFootnotes($b)
    $null = $x::UseTaskLists($b)
    $null = $x::UseAutoLinks($b, $null)
    try { $null = $x::UseAlertBlocks($b, $null) } catch { Write-Log "alert blocks unavailable: $_" }
    $b.Build()
}

function Convert-Document {
    param([string]$FilePath)
    $text = Read-TextFile $FilePath
    $ext = [IO.Path]::GetExtension($FilePath)
    if ($script:MarkdownExts.Contains($ext)) {
        $front = $null
        $m = $script:FrontMatterRx.Match($text)
        if ($m.Success) { $front = $m.Groups[1].Value }
        return @{ kind = 'markdown'; html = [Markdig.Markdown]::ToHtml($text, $script:Pipeline, $null); front = $front }
    }
    $lang = [string]$script:CodeExts[$ext]
    $class = if ($lang) { " class=`"language-$lang`"" } else { '' }
    @{ kind = 'code'; html = "<pre><code$class>" + [System.Net.WebUtility]::HtmlEncode($text) + '</code></pre>'; front = $null }
}

function Open-Document {
    param([string]$FilePath, [string]$Anchor, [string]$Find, [int]$HitIndex = 0, [string]$Nav = 'push', [switch]$Refresh)
    if ((Test-DevicePath $FilePath) -or (Test-ReservedDeviceName $FilePath)) {
        Send-Notice 'error' 'Cannot open a device path.'
        return
    }
    $fi = [IO.FileInfo]::new($FilePath)
    if (($fi.Attributes -band ([IO.FileAttributes]::Directory -bor [IO.FileAttributes]::Device)) -ne 0) {
        Send-Notice 'error' "$($fi.Name) is not a regular file."
        return
    }
    if ($fi.Length -gt $script:MaxFileBytes) {
        Send-Notice 'error' ('{0} is {1:N0} MB - too large to render.' -f $fi.Name, ($fi.Length / 1MB))
        return
    }
    $doc = Convert-Document $fi.FullName
    $null = $script:OpenedPaths.Add($fi.FullName)
    $script:Current = @{ Path = $fi.FullName; Stamp = "$($fi.LastWriteTimeUtc.Ticks):$($fi.Length)"; Missing = $false }
    $script:PendingStamp = $null
    $script:Form.Text = "$($fi.Name) - MD Reader"
    Send-Message @{
        type     = 'doc'
        path     = $fi.FullName
        name     = $fi.Name
        dir      = $fi.DirectoryName
        url      = ConvertTo-FileUrl $fi.FullName
        baseUrl  = ConvertTo-FileUrl $fi.DirectoryName -AsDirectory
        kind     = $doc.kind
        html     = $doc.html
        front    = $doc.front
        modified = $fi.LastWriteTimeUtc.ToString('o')
        size     = $fi.Length
        refresh  = [bool]$Refresh
        nav      = $Nav
        anchor   = $Anchor
        find     = $Find
        hitIndex = $HitIndex
    }
    if (-not $Refresh -and -not $TestOut) { Add-Recent $fi.FullName }
}

function Open-Target {
    param([string]$Target, [string]$Anchor, [string]$Find, [int]$HitIndex = 0, [string]$Nav = 'push', [switch]$AllowUnc)
    if (-not $Target) { return }
    if (Test-DevicePath $Target) { Send-Notice 'error' 'That link does not point to a local file.'; return }
    if (-not $AllowUnc -and -not (Test-DocumentPathAllowed $Target)) {
        Send-Notice 'error' 'Blocked link to a network path.'
        return
    }
    try { $full = [IO.Path]::GetFullPath($Target) } catch { Send-Notice 'error' "Not a valid path: $Target"; return }
    if (Test-DevicePath $full) { Send-Notice 'error' 'That link does not point to a local file.'; return }
    if (-not $AllowUnc -and -not (Test-DocumentPathAllowed $full)) {
        Send-Notice 'error' 'Blocked link to a network path.'
        return
    }
    if (Test-ReservedDeviceName $full) { Send-Notice 'error' 'That link does not point to a local file.'; return }
    if ([IO.Directory]::Exists($full)) { Send-Files $full -Reveal; return }
    if (-not [IO.File]::Exists($full)) {
        # Wiki-style links often leave the extension off.
        if (-not [IO.Path]::HasExtension($full) -and [IO.File]::Exists("$full.md")) { $full = "$full.md" }
        else { Send-Notice 'error' "File not found: $full"; return }
    }
    $ext = [IO.Path]::GetExtension($full)
    if ($script:MarkdownExts.Contains($ext) -or $script:CodeExts.ContainsKey($ext) -or -not $ext) {
        Open-Document -FilePath $full -Anchor $Anchor -Find $Find -HitIndex $HitIndex -Nav $Nav
    } else {
        # Never launch arbitrary files from a link in a document; just point at them.
        Send-Notice 'info' "$([IO.Path]::GetFileName($full)) is not a text file - showing it in File Explorer."
        Show-InExplorer $full
    }
}

function Show-InExplorer {
    param([string]$Target)
    if ((Test-DevicePath $Target) -or (Test-ReservedDeviceName $Target)) { return }
    if ([IO.File]::Exists($Target)) { Start-Process -FilePath explorer.exe -ArgumentList "/select,`"$Target`"" }
    elseif ([IO.Directory]::Exists($Target)) { Start-Process -FilePath explorer.exe -ArgumentList "`"$Target`"" }
}

# ---------------------------------------------------------------- folder list and search

function Get-DirStamp {
    param([string]$Dir)
    try { [IO.Directory]::GetLastWriteTimeUtc($Dir).Ticks } catch { 0 }
}

function Send-Files {
    param([string]$Dir, [switch]$Reveal)
    $dirs = [System.Collections.Generic.List[object]]::new()
    $files = [System.Collections.Generic.List[object]]::new()
    $err = $null
    $di = [IO.DirectoryInfo]::new($Dir)
    try {
        $skip = [IO.FileAttributes]::Hidden -bor [IO.FileAttributes]::System
        foreach ($d in $di.EnumerateDirectories()) {
            if (($d.Attributes -band $skip) -or $d.Name -in '.git', 'node_modules') { continue }
            $dirs.Add(@{ name = $d.Name; path = $d.FullName })
        }
        foreach ($f in $di.EnumerateFiles()) {
            if (-not $script:MarkdownExts.Contains($f.Extension)) { continue }
            $files.Add(@{ name = $f.Name; path = $f.FullName; modified = $f.LastWriteTimeUtc.ToString('o'); size = $f.Length })
        }
    } catch { $err = $_.Exception.Message }
    $script:ListDir = $di.FullName
    $script:ListStamp = Get-DirStamp $di.FullName
    Send-Message @{
        type   = 'files'
        dir    = $di.FullName
        name   = $di.Name
        parent = if ($di.Parent) { $di.Parent.FullName } else { $null }
        dirs   = @($dirs | Sort-Object { $_.name })
        files  = @($files)
        error  = $err
        reveal = [bool]$Reveal
    }
}

function Search-Folder {
    param([string]$Dir, [string]$Query, [int]$Id)
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $hits = [System.Collections.Generic.List[object]]::new()
    $scanned = 0; $total = 0; $truncated = $false
    $ic = [StringComparison]::OrdinalIgnoreCase
    $opts = [IO.EnumerationOptions]::new()
    $opts.RecurseSubdirectories = $true
    $opts.IgnoreInaccessible = $true
    $opts.MaxRecursionDepth = 8
    $opts.AttributesToSkip = [IO.FileAttributes]::Hidden -bor [IO.FileAttributes]::System
    try {
        foreach ($f in [IO.Directory]::EnumerateFiles($Dir, '*', $opts)) {
            if (-not $script:MarkdownExts.Contains([IO.Path]::GetExtension($f))) { continue }
            if ($f -match '[\\/](node_modules|\.git)[\\/]') { continue }
            # Runs on the UI thread, so keep it bounded.
            if ($scanned -ge 5000 -or $total -ge 500 -or $sw.ElapsedMilliseconds -gt 2500) { $truncated = $true; break }
            $scanned++
            $nameHit = [IO.Path]::GetFileName($f).IndexOf($Query, $ic) -ge 0
            try { $text = Read-TextFile $f } catch { continue }
            if (-not $nameHit -and $text.IndexOf($Query, $ic) -lt 0) { continue }
            $lines = [System.Collections.Generic.List[object]]::new()
            $occ = 0
            $n = 0
            foreach ($line in $text.Split("`n")) {
                $n++
                $pos = $line.IndexOf($Query, $ic)
                if ($pos -lt 0) { continue }
                if ($lines.Count -lt 6) {
                    $start = [Math]::Max(0, $pos - 48)
                    $len = [Math]::Min($line.Length - $start, 170)
                    $snip = $line.Substring($start, $len).Trim()
                    if ($start -gt 0) { $snip = [char]0x2026 + $snip }
                    if ($start + $len -lt $line.TrimEnd().Length) { $snip += [char]0x2026 }
                    $lines.Add(@{ n = $n; text = $snip; occ = $occ })
                }
                while ($pos -ge 0) { $occ++; $pos = $line.IndexOf($Query, $pos + $Query.Length, $ic) }
            }
            $total += $occ
            $hits.Add(@{ path = $f; rel = [IO.Path]::GetRelativePath($Dir, $f); count = $occ; nameHit = $nameHit; lines = @($lines) })
        }
    } catch { Write-Log "search: $_" }
    Send-Message @{
        type = 'searchResults'; id = $Id; query = $Query; dir = $Dir
        hits = @($hits | Sort-Object @{ Expression = { $_.nameHit }; Descending = $true }, @{ Expression = { $_.count }; Descending = $true })
        scanned = $scanned; total = $total; truncated = $truncated; ms = $sw.ElapsedMilliseconds
    }
}

# ---------------------------------------------------------------- actions

function Show-OpenDialog {
    $dlg = [System.Windows.Forms.OpenFileDialog]::new()
    $dlg.Title = 'Open markdown file'
    $dlg.Filter = 'Markdown (*.md;*.markdown;*.mdown;*.mkd;*.mdx)|*.md;*.markdown;*.mdown;*.mkd;*.mdx|Text files (*.txt;*.log)|*.txt;*.log|All files (*.*)|*.*'
    if ($script:Current) { $dlg.InitialDirectory = [IO.Path]::GetDirectoryName($script:Current.Path) }
    elseif ($script:ListDir) { $dlg.InitialDirectory = $script:ListDir }
    if ($dlg.ShowDialog($script:Form) -eq [System.Windows.Forms.DialogResult]::OK) { Open-Target $dlg.FileName -AllowUnc }
    $dlg.Dispose()
}

function Show-FolderDialog {
    $dlg = [System.Windows.Forms.FolderBrowserDialog]::new()
    $dlg.Description = 'Choose a folder of markdown files'
    $dlg.UseDescriptionForTitle = $true
    if ($script:ListDir) { $dlg.SelectedPath = $script:ListDir }
    if ($dlg.ShowDialog($script:Form) -eq [System.Windows.Forms.DialogResult]::OK) { Send-Files $dlg.SelectedPath -Reveal }
    $dlg.Dispose()
}

function Save-Pdf {
    if (-not $script:Current) { return }
    if ($TestOut) {
        $script:PdfPath = Join-Path $TestOut 'test.pdf'   # test runs have nobody to answer a dialog
    } else {
        $dlg = [System.Windows.Forms.SaveFileDialog]::new()
        $dlg.Title = 'Save as PDF'
        $dlg.Filter = 'PDF document (*.pdf)|*.pdf'
        $dlg.FileName = [IO.Path]::GetFileNameWithoutExtension($script:Current.Path) + '.pdf'
        $dlg.InitialDirectory = [IO.Path]::GetDirectoryName($script:Current.Path)
        $ok = $dlg.ShowDialog($script:Form) -eq [System.Windows.Forms.DialogResult]::OK
        $script:PdfPath = $dlg.FileName
        $dlg.Dispose()
        if (-not $ok) { return }
    }
    $ps = $script:Core.Environment.CreatePrintSettings()
    $ps.ShouldPrintBackgrounds = $true
    $ps.ShouldPrintHeaderAndFooter = $false
    $task = $script:Core.PrintToPdfAsync($script:PdfPath, $ps)
    $null = $task.ContinueWith([Action[System.Threading.Tasks.Task]] {
            param($t)
            try {
                if (-not $t.IsFaulted -and $t.Result) { Send-Notice 'ok' "Saved $([IO.Path]::GetFileName($script:PdfPath))" $script:PdfPath }
                else { Send-Notice 'error' 'Could not write the PDF. Is it open in another program?' }
            } catch { Write-Log "pdf: $_" }
        }, $script:UiScheduler)
}

function Send-Init {
    $recent = foreach ($p in @($script:Settings.recent)) {
        if ($p -and [IO.File]::Exists($p)) { @{ path = $p; name = [IO.Path]::GetFileName($p); dir = [IO.Path]::GetDirectoryName($p) } }
    }
    Send-Message @{
        type    = 'init'
        version = $script:Version
        editor  = [IO.Path]::GetFileNameWithoutExtension((Get-Editor))
        recent  = @($recent)
    }
}

function Invoke-HostMessage {
    param($Msg, $Attached)
    switch ([string]$Msg.type) {
        'drop' {
            # Files dropped on the window arrive as CoreWebView2File objects carrying their real path.
            foreach ($file in @($Attached)) {
                if ($file -and $file.Path) { Open-Target ([string]$file.Path) -AllowUnc; break }
            }
        }
        'ready' {
            Send-Init
            if ($script:Current) { Open-Target $script:Current.Path -Nav 'reload' -AllowUnc }   # page was reloaded (F5)
            elseif ($script:StartPath) { Open-Target $script:StartPath -AllowUnc }
            elseif ($TestOut) { Start-TestCapture }
        }
        'open' {
            $fromUrl = [bool]$Msg.url
            $target = if ($fromUrl) { ConvertFrom-FileUrl ([string]$Msg.url) } else { [string]$Msg.path }
            if (-not $target) { Send-Notice 'error' 'That link does not point to a local file.'; return }
            $nav = if ($Msg.nav) { [string]$Msg.nav } else { 'push' }
            $allowUnc = $false
            if (-not $fromUrl -and -not (Test-DevicePath $target) -and ($target -match '\A[/\\]{2}')) {
                $tRoot = Get-UncRoot $target
                $listRoot = if ($script:ListDir) { Get-UncRoot $script:ListDir } else { $null }
                if ($script:OpenedPaths.Contains($target) -or (@($script:Settings.recent) -contains $target) -or ($tRoot -and $listRoot -and $tRoot -eq $listRoot)) {
                    $allowUnc = $true
                }
            }
            Open-Target -Target $target -Anchor ([string]$Msg.anchor) -Find ([string]$Msg.find) -HitIndex ([int]$Msg.hitIndex) -Nav $nav -AllowUnc:$allowUnc
        }
        'list'       { if ($Msg.dir) { Send-Files ([string]$Msg.dir) } }
        'search'     { if ($Msg.dir -and $Msg.query) { Search-Folder -Dir ([string]$Msg.dir) -Query ([string]$Msg.query) -Id ([int]$Msg.id) } }
        'external' {
            $u = [string]$Msg.url
            if ($u -match '\A(?:https?://|mailto:)[^\s"''<>`\x00-\x1f\x7f]+\z') { Start-Process -FilePath $u }
        }
        'pick'       { Show-OpenDialog }
        'pickFolder' { Show-FolderDialog }
        'pdf'        { Save-Pdf }
        'edit'       { if ($script:Current) { Start-Process -FilePath (Get-Editor) -ArgumentList "`"$($script:Current.Path)`"" } }
        'reveal'     { $p = if ($Msg.path) { [string]$Msg.path } elseif ($script:Current) { $script:Current.Path }; if ($p) { Show-InExplorer $p } }
        'pref' {
            if ([string]$Msg.theme -in 'auto', 'light', 'sepia', 'dark', 'matrix') {
                $script:Settings.theme = [string]$Msg.theme
                Set-WindowTheme
                if (-not $TestOut) { Save-Settings }
            }
        }
        'rendered'   { Start-TestCapture }
        'log'        { Write-Log "page: $($Msg.text)" }
    }
}

function Invoke-WatchTick {
    if ($script:Current) {
        $p = $script:Current.Path
        if ([IO.File]::Exists($p)) {
            $fi = [IO.FileInfo]::new($p)
            $stamp = "$($fi.LastWriteTimeUtc.Ticks):$($fi.Length)"
            if ($stamp -ne $script:Current.Stamp -or $script:Current.Missing) {
                # Wait for one quiet tick so a half-written file is not rendered.
                if ($script:PendingStamp -eq $stamp) { Open-Document -FilePath $p -Refresh }
                else { $script:PendingStamp = $stamp }
            }
        } elseif (-not $script:Current.Missing) {
            $script:Current.Missing = $true
            Send-Notice 'error' "$([IO.Path]::GetFileName($p)) was moved or deleted."
        }
    }
    if ($script:ListDir) {
        $stamp = Get-DirStamp $script:ListDir
        if ($stamp -ne $script:ListStamp) { Send-Files $script:ListDir }
    }
}

function Start-TestCapture {
    if ($script:TestStarted -or -not $TestOut) { return }
    $script:TestStarted = $true
    $null = New-Item -ItemType Directory -Force -Path $TestOut
    if ($TestScript) { $null = $script:Core.ExecuteScriptAsync((Get-Content -LiteralPath $TestScript -Raw)) }
    $script:TestTimer = [System.Windows.Forms.Timer]::new()
    $script:TestTimer.Interval = [Math]::Max(100, $TestDelayMs)
    $script:TestTimer.add_Tick({
            $script:TestTimer.Stop()
            $t2 = $script:Core.ExecuteScriptAsync('JSON.stringify(window.__mdrDebug ? window.__mdrDebug() : null)')
            $null = $t2.ContinueWith([Action[System.Threading.Tasks.Task]] {
                    param($t)
                    try {
                        $inner = if ($t.IsFaulted) { '{"error":"debug script failed"}' } else { $t.Result | ConvertFrom-Json }
                        Set-Content -LiteralPath (Join-Path $TestOut 'result.json') -Value $inner -Encoding utf8
                        $script:ShotStream = [IO.File]::Create((Join-Path $TestOut 'shot.png'))
                        $t3 = $script:Core.CapturePreviewAsync([Microsoft.Web.WebView2.Core.CoreWebView2CapturePreviewImageFormat]::Png, $script:ShotStream)
                        $null = $t3.ContinueWith([Action[System.Threading.Tasks.Task]] {
                                param($t)
                                try { $script:ShotStream.Dispose() } catch { }
                                $script:Form.Close()
                            }, $script:UiScheduler)
                    } catch { Write-Log "test capture: $_"; $script:Form.Close() }
                }, $script:UiScheduler)
        })
    $script:TestTimer.Start()
}

# ---------------------------------------------------------------- WebView2 wiring

function Initialize-Core {
    $core = $script:WebView.CoreWebView2
    $script:Core = $core

    $s = $core.Settings
    $s.AreDevToolsEnabled = [bool]$Dev
    $s.IsStatusBarEnabled = $false
    $s.IsPasswordAutosaveEnabled = $false
    $s.IsGeneralAutofillEnabled = $false
    $s.IsSwipeNavigationEnabled = $false

    $all = [Microsoft.Web.WebView2.Core.CoreWebView2WebResourceContext]::All
    $core.AddWebResourceRequestedFilter("https://$($script:AppHost)/*", $all)
    $core.AddWebResourceRequestedFilter("https://$($script:FileHost)/*", $all)

    # Every request to the two made-up hosts is answered here, from disk. Nothing reaches the network.
    $core.add_WebResourceRequested({
            param($sender, $e)
            try {
                $u = [Uri]$e.Request.Uri
                if ($u.Host -eq $script:AppHost) {
                    $name = $u.AbsolutePath.TrimStart('/')
                    if ($script:AppFiles.ContainsKey($name)) {
                        $bytes = [IO.File]::ReadAllBytes((Join-Path $script:AppDir $name))
                        $headers = "Content-Type: $($script:AppFiles[$name])`r`nCache-Control: no-store`r`nX-Content-Type-Options: nosniff"
                        if ($name -eq 'viewer.html') { $headers += "`r`nContent-Security-Policy: $($script:Csp)" }
                        $e.Response = New-Response $bytes 200 'OK' $headers
                        return
                    }
                } elseif ($u.Host -eq $script:FileHost) {
                    $p = ConvertFrom-FileUrl $e.Request.Uri
                    if ($p) {
                        $mime = $script:ImageTypes[[IO.Path]::GetExtension($p).ToLowerInvariant()]
                        if ($mime) {
                            $bytes = Read-RegularFileBytes $p $script:MaxFileBytes
                            if ($null -ne $bytes) {
                                $e.Response = New-Response $bytes 200 'OK' "Content-Type: $mime`r`nCache-Control: no-store`r`nX-Content-Type-Options: nosniff"
                                return
                            }
                        }
                    }
                }
                $e.Response = New-Response $null 404 'Not Found' 'Content-Type: text/plain'
            } catch {
                Write-Log "resource $($e.Request.Uri): $_"
                try { $e.Response = New-Response $null 500 'Error' 'Content-Type: text/plain' } catch { }
            }
        })

    # The window only ever shows the viewer page. A file dropped onto it arrives here as a file:// navigation.
    $core.add_NavigationStarting({
            param($sender, $e)
            try {
                $u = [Uri]$e.Uri
                if ($u.Scheme -eq 'https' -and $u.Host -eq $script:AppHost) { return }
                $e.Cancel = $true
                if ($u.IsFile) { Open-Target $u.LocalPath }
            } catch { $e.Cancel = $true; Write-Log "navigation: $_" }
        })
    $core.add_NewWindowRequested({ param($sender, $e) $e.Handled = $true })

    $core.add_ContextMenuRequested({
            param($sender, $e)
            if ($Dev) { return }
            try {
                $keep = 'copy', 'cut', 'paste', 'undo', 'redo', 'selectAll', 'copyLinkLocation', 'copyImage', 'print'
                $items = $e.MenuItems
                for ($i = $items.Count - 1; $i -ge 0; $i--) {
                    if ($keep -notcontains $items[$i].Name) { $items.RemoveAt($i) }
                }
            } catch { }
        })

    $core.add_WebMessageReceived({
            param($sender, $e)
            try {
                if (-not ([string]$e.Source).StartsWith("https://$($script:AppHost)/")) { return }
                Invoke-HostMessage ($e.WebMessageAsJson | ConvertFrom-Json) $e.AdditionalObjects
            } catch {
                Write-Log "message: $_`n$($_.ScriptStackTrace)"
                try { Send-Notice 'error' $_.Exception.Message } catch { }
            }
        })

    $core.Navigate("https://$($script:AppHost)/viewer.html?theme=$($script:Settings.theme)")
    $script:WatchTimer.Start()
}

# ---------------------------------------------------------------- main

try {
    $null = New-Item -ItemType Directory -Force -Path $script:DataDir
    if ([IO.File]::Exists($script:LogFile) -and ([IO.FileInfo]::new($script:LogFile)).Length -gt 1MB) { Remove-Item -LiteralPath $script:LogFile -Force }

    Add-Type -AssemblyName System.Windows.Forms, System.Drawing
    Add-Type -LiteralPath (Join-Path $PSHOME 'Markdig.Signed.dll')
    Add-Type -LiteralPath (Join-Path $script:LibDir 'Microsoft.Web.WebView2.Core.dll')
    Add-Type -LiteralPath (Join-Path $script:LibDir 'Microsoft.Web.WebView2.WinForms.dll')
    [Microsoft.Web.WebView2.Core.CoreWebView2Environment]::SetLoaderDllFolderPath($script:LibDir)

    $script:HasNative = $false
    $nativeDll = Join-Path $script:LibDir 'MDReader.Native.dll'
    if ([IO.File]::Exists($nativeDll)) {
        try {
            Add-Type -LiteralPath $nativeDll
            [MDReader.Native]::SetAppId('MDReader.App')   # own taskbar group instead of PowerShell's
            $script:HasNative = $true
        } catch { Write-Log "native helper not loaded: $_" }
    }

    $script:Settings = Read-Settings
    $script:Pipeline = New-MarkdownPipeline
    $script:FrontMatterRx = [regex]::new('\A---[ \t]*\r?\n(.*?)\r?\n(?:---|\.\.\.)[ \t]*(?:\r?\n|\z)', [System.Text.RegularExpressions.RegexOptions]::Singleline)
    if ($Path) { $script:StartPath = [IO.Path]::GetFullPath($Path.Trim('"'), (Get-Location).ProviderPath) }

    try { $null = [System.Windows.Forms.Application]::SetHighDpiMode([System.Windows.Forms.HighDpiMode]::PerMonitorV2) } catch { }
    [System.Windows.Forms.Application]::EnableVisualStyles()

    $form = [System.Windows.Forms.Form]::new()
    $script:Form = $form
    $form.Text = 'MD Reader'
    $form.MinimumSize = [System.Drawing.Size]::new(560, 380)
    $ico = Join-Path $script:AppDir 'mdreader.ico'
    if ([IO.File]::Exists($ico)) { $form.Icon = [System.Drawing.Icon]::new($ico) }

    $scale = $form.DeviceDpi / 96.0
    $area = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
    $w = [Math]::Min([int](1220 * $scale), $area.Width - 40)
    $h = [Math]::Min([int](880 * $scale), $area.Height - 40)
    $form.StartPosition = [System.Windows.Forms.FormStartPosition]::Manual
    $form.Bounds = [System.Drawing.Rectangle]::new($area.X + [int](($area.Width - $w) / 2), $area.Y + [int](($area.Height - $h) / 2), $w, $h)
    $saved = $script:Settings.window
    if ($saved -and -not $TestOut) {
        try {
            $r = [System.Drawing.Rectangle]::new([int]$saved.x, [int]$saved.y, [int]$saved.w, [int]$saved.h)
            $onScreen = [System.Windows.Forms.Screen]::AllScreens | Where-Object { $_.WorkingArea.IntersectsWith($r) }
            if ($onScreen -and $r.Width -ge 400 -and $r.Height -ge 300) { $form.Bounds = $r }
            if ($saved.max) { $form.WindowState = [System.Windows.Forms.FormWindowState]::Maximized }
        } catch { }
    }
    if ($TestOut) { $form.Size = [System.Drawing.Size]::new([int](1280 * $scale), [int](900 * $scale)) }

    if (-not [System.Threading.SynchronizationContext]::Current) {
        [System.Threading.SynchronizationContext]::SetSynchronizationContext([System.Windows.Forms.WindowsFormsSynchronizationContext]::new())
    }
    $script:UiScheduler = [System.Threading.Tasks.TaskScheduler]::FromCurrentSynchronizationContext()

    $wv = [Microsoft.Web.WebView2.WinForms.WebView2]::new()
    $script:WebView = $wv
    $wv.Dock = [System.Windows.Forms.DockStyle]::Fill
    $props = [Microsoft.Web.WebView2.WinForms.CoreWebView2CreationProperties]::new()
    $props.UserDataFolder = Join-Path $script:DataDir 'WebView2'
    $wv.CreationProperties = $props
    $form.Controls.Add($wv)
    Set-WindowTheme

    $script:WatchTimer = [System.Windows.Forms.Timer]::new()
    $script:WatchTimer.Interval = 600
    $script:WatchTimer.add_Tick({ try { Invoke-WatchTick } catch { Write-Log "watch: $_" } })

    $wv.add_CoreWebView2InitializationCompleted({
            param($sender, $e)
            try {
                if (-not $e.IsSuccess) { throw $e.InitializationException }
                Initialize-Core
            } catch {
                Write-Log "init: $_"
                [System.Windows.Forms.MessageBox]::Show("MD Reader could not start its web view.`n`n$_", 'MD Reader', 'OK', 'Error') | Out-Null
                $script:Form.Close()
            }
        })
    $form.add_Shown({ try { $null = $script:WebView.EnsureCoreWebView2Async($null) } catch { Write-Log "ensure: $_" } })
    $form.add_Activated({ try { $script:WebView.Focus() | Out-Null } catch { } })
    $form.add_FormClosing({
            try {
                $script:WatchTimer.Stop()
                if (-not $TestOut) {
                    $f = $script:Form
                    $b = if ($f.WindowState -eq [System.Windows.Forms.FormWindowState]::Normal) { $f.Bounds } else { $f.RestoreBounds }
                    $latest = Read-Settings
                    $latest.theme = $script:Settings.theme
                    $latest.window = @{ x = $b.X; y = $b.Y; w = $b.Width; h = $b.Height; max = ($f.WindowState -eq [System.Windows.Forms.FormWindowState]::Maximized) }
                    $script:Settings = $latest
                    Save-Settings
                }
            } catch { Write-Log "closing: $_" }
        })

    [System.Windows.Forms.Application]::Run($form)
} catch {
    Write-Log "fatal: $_`n$($_.ScriptStackTrace)"
    try { [System.Windows.Forms.MessageBox]::Show("MD Reader hit an error and has to close.`n`n$_", 'MD Reader', 'OK', 'Error') | Out-Null } catch { }
    exit 1
}
