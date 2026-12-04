#requires -Version 7.2
<#
.SYNOPSIS
    Removes what Install.ps1 added. The program folder itself is left alone - delete it by hand if you want.
.PARAMETER RemoveData
    Also delete saved settings, recent files and the web view cache in %LOCALAPPDATA%\MDReader.
#>
[CmdletBinding()]
param([switch]$RemoveData)

$ErrorActionPreference = 'Stop'
$classes = 'HKCU:\Software\Classes'
$progId = 'MDReader.Markdown'

foreach ($key in "$classes\Applications\MDReader.exe", "$classes\$progId") {
    if (Test-Path -LiteralPath $key) { Remove-Item -LiteralPath $key -Recurse -Force; "removed $key" }
}
foreach ($ext in '.md', '.markdown', '.mdown', '.mkd') {
    $key = "$classes\$ext\OpenWithProgids"
    if ((Test-Path -LiteralPath $key) -and (Get-Item -LiteralPath $key).GetValueNames() -contains $progId) {
        Remove-ItemProperty -LiteralPath $key -Name $progId
        "removed $progId from $key"
    }
}

$lnk = Join-Path ([Environment]::GetFolderPath('Programs')) 'MD Reader.lnk'
if (Test-Path -LiteralPath $lnk) { Remove-Item -LiteralPath $lnk -Force; "removed $lnk" }

if ($RemoveData) {
    $data = Join-Path $env:LOCALAPPDATA 'MDReader'
    if (Test-Path -LiteralPath $data) { Remove-Item -LiteralPath $data -Recurse -Force; "removed $data" }
}

try {
    Add-Type -LiteralPath (Join-Path $PSScriptRoot 'lib\MDReader.Native.dll')
    [MDReader.Native]::NotifyAssociationsChanged()
} catch { }

'If MD Reader was your default for .md files, Windows will ask what to use next time you open one.'
