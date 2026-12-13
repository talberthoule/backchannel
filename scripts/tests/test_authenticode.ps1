# Integration check using two SDK files. No signing keys or trust-store changes.
param([string]$SdkBin)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

if (!$SdkBin) {
    $kits = Join-Path ${env:ProgramFiles(x86)} 'Windows Kits/10/bin'
    $installed = Get-ChildItem -LiteralPath $kits -Directory |
        Where-Object { $_.Name -match '^10\.0\.\d+\.\d+$' } |
        Sort-Object { [version]$_.Name } -Descending
    foreach ($version in $installed) {
        $bin = Join-Path $version.FullName 'x64'
        if ((Test-Path -LiteralPath "$bin/signtool.exe" -PathType Leaf) -and
            (Test-Path -LiteralPath "$bin/makeappx.exe" -PathType Leaf)) {
            $SdkBin = $bin
            break
        }
    }
    if (!$SdkBin) { throw 'No x64 Windows SDK with SignTool and MakeAppx installed' }
}

$verify = Join-Path $PSScriptRoot '../verify_authenticode.ps1'
$tool = Join-Path $SdkBin 'signtool.exe'
$sample = Join-Path $SdkBin 'makeappx.exe'
# Only this test derives a pin from the fixture. The production controller
# must supply its own approved pin independently of the release archive.
$cert = [Security.Cryptography.X509Certificates.X509Certificate]::CreateFromSignedFile($sample)
$sha = [Security.Cryptography.SHA256]::Create()
try {
    $pin = [BitConverter]::ToString($sha.ComputeHash($cert.GetRawCertData())).Replace('-', '')
} finally {
    $sha.Dispose()
    $cert.Dispose()
}
& $verify -Path $sample -SignerSha256 $pin -SignToolPath $tool
$rejected = $false
try {
    & $verify -Path $sample -SignerSha256 ('0' * 64) -SignToolPath $tool
} catch {
    if ($_.Exception.Message -notlike 'Unexpected signer for *') { throw }
    $rejected = $true
}
if (!$rejected) { throw 'Accepted SDK sample with the wrong certificate pin' }
Write-Host 'Windows SDK sample passed the embedded signature, pin, timestamp and wrong-pin checks'
