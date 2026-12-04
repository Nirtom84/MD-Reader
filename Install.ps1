#requires -Version 7.2
<#
.SYNOPSIS
    Adds MD Reader to the "Open with" list for markdown files, for the current user only.
.DESCRIPTION
    Writes under HKCU\Software\Classes - no admin rights, nothing machine-wide. It does NOT change
    your default program: Windows only lets you do that yourself (right-click a .md file >
    Open with > Choose another app > MD Reader > Always).
    Safe to run again, for example after moving this folder.
.PARAMETER StartMenu
    Also create a Start menu shortcut.
#>
[CmdletBinding()]
param([switch]$StartMenu)

$ErrorActionPreference = 'Stop'
$exe = Join-Path $PSScriptRoot 'MDReader.exe'
if (-not (Test-Path -LiteralPath $exe)) { throw 'MDReader.exe is missing - run Build.ps1 first.' }

$classes = 'HKCU:\Software\Classes'
$progId = 'MDReader.Markdown'
$command = "`"$exe`" `"%1`""
$icon = "`"$exe`",0"
$extensions = '.md', '.markdown', '.mdown', '.mkd'

function Set-Default {
    param([string]$Key, [string]$Value)
    if (-not (Test-Path -LiteralPath $Key)) { $null = New-Item -Path $Key -Force }
    Set-Item -LiteralPath $Key -Value $Value
}

# The program itself: name, icon, and how to start it with a file.
$app = "$classes\Applications\MDReader.exe"
Set-Default "$app\shell\open\command" $command
Set-Default "$app\DefaultIcon" $icon
Set-ItemProperty -LiteralPath $app -Name FriendlyAppName -Value 'MD Reader'
if (-not (Test-Path -LiteralPath "$app\SupportedTypes")) { $null = New-Item -Path "$app\SupportedTypes" -Force }
foreach ($ext in $extensions) { $null = New-ItemProperty -LiteralPath "$app\SupportedTypes" -Name $ext -Value '' -PropertyType String -Force }

# A file type that points at it, offered for each markdown extension.
Set-Default "$classes\$progId" 'Markdown Document'
Set-Default "$classes\$progId\DefaultIcon" $icon
Set-Default "$classes\$progId\shell\open\command" $command
Set-ItemProperty -LiteralPath "$classes\$progId\shell\open" -Name FriendlyAppName -Value 'MD Reader'
foreach ($ext in $extensions) {
    $key = "$classes\$ext\OpenWithProgids"
    if (-not (Test-Path -LiteralPath $key)) { $null = New-Item -Path $key -Force }
    $null = New-ItemProperty -LiteralPath $key -Name $progId -Value '' -PropertyType String -Force
}

if ($StartMenu) {
    $lnk = Join-Path ([Environment]::GetFolderPath('Programs')) 'MD Reader.lnk'
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($lnk)
    $shortcut.TargetPath = $exe
    $shortcut.WorkingDirectory = $PSScriptRoot
    $shortcut.Description = 'Markdown reader'
    $shortcut.Save()
    "Start menu shortcut: $lnk"
}

# Tell Explorer the list changed so it shows up without signing out.
try {
    Add-Type -LiteralPath (Join-Path $PSScriptRoot 'lib\MDReader.Native.dll')
    [MDReader.Native]::NotifyAssociationsChanged()
} catch { Write-Warning "Could not notify Explorer ($_). MD Reader will appear after you sign out and back in." }

"Registered MD Reader for: $($extensions -join ', ')"
'To make it the default: right-click a .md file > Open with > Choose another app > MD Reader > Always.'
