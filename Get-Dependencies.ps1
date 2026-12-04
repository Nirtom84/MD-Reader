#requires -Version 7.2
<#
.SYNOPSIS
    Downloads the Microsoft WebView2 SDK files MD Reader needs into lib\.
.DESCRIPTION
    The three DLLs are Microsoft's, so they are not kept in the repository. This fetches the
    official NuGet package, checks it, and copies out only what is needed:
        Microsoft.Web.WebView2.Core.dll, Microsoft.Web.WebView2.WinForms.dll, WebView2Loader.dll

    Two checks must pass before anything is copied:
      1. The package matches the SHA-256 recorded below (pinned version only).
      2. Each DLL carries a valid Authenticode signature from Microsoft Corporation.
.PARAMETER Version
    Package version to fetch. For any version other than the pinned one there is no recorded
    checksum, so only the signature check applies.
#>
[CmdletBinding()]
param([string]$Version = '1.0.4370.26')

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$pinned = @{ '1.0.4370.26' = '1C0DACAC84B70109B3FD42F90C53A0BA942ABC3A87590D7A4E0CCD86E4A06CF4' }

$arch = switch ([System.Runtime.InteropServices.RuntimeInformation]::ProcessArchitecture) {
    'X64'   { 'win-x64' }
    'Arm64' { 'win-arm64' }
    'X86'   { 'win-x86' }
    default { throw "Unsupported processor architecture: $_" }
}
$wanted = @(
    'lib_manual/netcoreapp3.0/Microsoft.Web.WebView2.Core.dll'
    'lib_manual/netcoreapp3.0/Microsoft.Web.WebView2.WinForms.dll'
    "runtimes/$arch/native/WebView2Loader.dll"
)

$lib = Join-Path $PSScriptRoot 'lib'
$work = Join-Path ([IO.Path]::GetTempPath()) ("mdreader-deps-" + [guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory -Path $work
try {
    $pkg = Join-Path $work 'webview2.nupkg'
    $url = "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$Version/microsoft.web.webview2.$Version.nupkg"
    "Downloading Microsoft.Web.WebView2 $Version from nuget.org"
    Invoke-WebRequest -Uri $url -OutFile $pkg

    $hash = (Get-FileHash -LiteralPath $pkg -Algorithm SHA256).Hash
    if ($pinned.ContainsKey($Version)) {
        if ($hash -ne $pinned[$Version]) { throw "Package checksum mismatch.`n  expected $($pinned[$Version])`n  got      $hash" }
        'Checksum matches the pinned value.'
    } else {
        Write-Warning "No pinned checksum for version $Version (SHA-256 $hash). Relying on the signature check only."
    }

    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [IO.Compression.ZipFile]::OpenRead($pkg)
    try {
        $files = foreach ($name in $wanted) {
            $entry = $zip.GetEntry($name)
            if (-not $entry) { throw "The package does not contain $name" }
            $dest = Join-Path $work ([IO.Path]::GetFileName($name))
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $dest, $true)
            $dest
        }
    } finally { $zip.Dispose() }

    foreach ($f in $files) {
        $sig = Get-AuthenticodeSignature -LiteralPath $f
        if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation') {
            throw "Signature check failed for $([IO.Path]::GetFileName($f)): $($sig.Status) / $($sig.SignerCertificate.Subject)"
        }
    }
    'All three DLLs are signed by Microsoft Corporation.'

    $null = New-Item -ItemType Directory -Force -Path $lib
    Copy-Item -LiteralPath $files -Destination $lib -Force
    "Copied to $lib"
} finally {
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}
