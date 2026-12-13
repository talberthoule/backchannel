# Inspect only the two first-party executables. Never execute an archive member.
[CmdletBinding(DefaultParameterSetName='Signed')]
param(
    [Parameter(Mandatory)][string]$Archive,
    [Parameter(Mandatory)][ValidatePattern('^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$')][string]$ReleaseRef,
    [Parameter(Mandatory, ParameterSetName='Unsigned')][switch]$ExpectUnsigned,
    [Parameter(Mandatory, ParameterSetName='Signed')][ValidatePattern('^[0-9A-Fa-f]{64}$')][string]$SignerSha256,
    [Parameter(Mandatory, ParameterSetName='Signed')][string]$SignToolPath
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
Add-Type -AssemblyName System.IO.Compression.FileSystem

function Confirm-ReleaseExecutable {
    param([string]$Path, [string]$ExpectedName, [string]$ExpectedVersion)
    $info = [Diagnostics.FileVersionInfo]::GetVersionInfo($Path)
    if ($info.OriginalFilename -cne $ExpectedName -or $info.ProductName -cne 'Backchannel' -or
        $info.ProductVersion -cne $ExpectedVersion -or $info.FileVersion -cne $ExpectedVersion) {
        throw "Incorrect product, filename or version resource for $ExpectedName ($ExpectedVersion)"
    }
    if ($ExpectUnsigned) {
        $signature = Get-AuthenticodeSignature -LiteralPath $Path
        if ($signature.Status -ne 'NotSigned') {
            throw "Unexpected signature on the unsigned release path for $ExpectedName"
        }
        Write-Host "$ExpectedName $ExpectedVersion is unsigned as declared"
        return
    }
    & "$PSScriptRoot/verify_authenticode.ps1" -Path $Path -SignerSha256 $SignerSha256 -SignToolPath $SignToolPath
    Write-Host "$ExpectedName $ExpectedVersion passed Windows signature verification"
}

if (!$ExpectUnsigned -and (!$SignerSha256 -or !$SignToolPath)) { throw 'Missing signing policy' }
$version = $ReleaseRef.Substring(1) + '.0'
$temp = Join-Path ([IO.Path]::GetTempPath()) ("bc-verify-" + [guid]::NewGuid().ToString('N'))
$zip = [IO.Compression.ZipFile]::OpenRead((Resolve-Path -LiteralPath $Archive).Path)
try {
    New-Item -Path $temp -ItemType Directory | Out-Null
    foreach ($name in 'Backchannel.exe', 'BackchannelUpdater.exe') {
        $target = "Backchannel/$name"
        $entries = @($zip.Entries | Where-Object { $_.FullName.Replace('\', '/') -eq $target })
        if ($entries.Count -ne 1 -or $entries[0].FullName.Replace('\', '/') -cne $target) {
            throw "Missing or ambiguous Windows archive member $target"
        }
        $path = Join-Path $temp $name
        [IO.Compression.ZipFileExtensions]::ExtractToFile($entries[0], $path)
        Confirm-ReleaseExecutable $path $name $version
    }
} finally {
    $zip.Dispose()
    foreach ($name in 'Backchannel.exe', 'BackchannelUpdater.exe') {
        $path = Join-Path $temp $name
        if (Test-Path -LiteralPath $path -PathType Leaf) { Remove-Item -LiteralPath $path }
    }
    if (Test-Path -LiteralPath $temp -PathType Container) { [IO.Directory]::Delete($temp) }
}
