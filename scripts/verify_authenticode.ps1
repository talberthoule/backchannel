# Verify a release file without executing it. The caller supplies the reviewed
# certificate pin and SDK location independently of the file being checked.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Path,
    [Parameter(Mandatory)][ValidatePattern('\A[0-9a-fA-F]{64}\z')][string]$SignerSha256,
    [Parameter(Mandatory)][string]$SignToolPath
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$file = Get-Item -LiteralPath $Path
$signature = Get-AuthenticodeSignature -LiteralPath $file.FullName
if ($signature.Status -ne 'Valid' -or $signature.SignatureType -ne 'Authenticode') {
    throw "Missing or invalid embedded Authenticode signature for $($file.Name)"
}
$hash = [Security.Cryptography.SHA256]::Create()
try {
    $fingerprint = [BitConverter]::ToString($hash.ComputeHash($signature.SignerCertificate.RawData)).Replace('-', '')
} finally {
    $hash.Dispose()
}
if ($fingerprint -ne $SignerSha256) { throw "Unexpected signer for $($file.Name)" }

# Do not resolve a command name from PATH, the working directory or the ZIP.
if ($SignToolPath -notmatch '\A[A-Za-z]:[\\/]' -or
    [IO.Path]::GetFileName($SignToolPath) -ine 'signtool.exe') {
    throw 'Expected an absolute local path to signtool.exe'
}
$tool = Get-Item -LiteralPath $SignToolPath
$vendor = Get-AuthenticodeSignature -LiteralPath $tool.FullName
if ($vendor.Status -ne 'Valid' -or $vendor.SignatureType -ne 'Authenticode' -or
    $vendor.SignerCertificate.Subject -notmatch '(?:^|, )O=Microsoft Corporation(?:,|$)' -or
    $tool.VersionInfo.OriginalFilename -ine 'signtool.exe') {
    throw 'Expected a Microsoft-signed Windows SDK SignTool'
}
& $tool.FullName verify /pa /all /tw $file.FullName
if ($LASTEXITCODE -ne 0) { throw "SignTool verification failed for $($file.Name)" }
