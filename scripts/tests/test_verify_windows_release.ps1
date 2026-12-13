# Windows PowerShell 5.1. Build disposable PE resources without signing or executing the fixtures.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
Add-Type -AssemblyName System.IO.Compression.FileSystem
$verify = Join-Path $PSScriptRoot '../verify_windows_release.ps1'
$work = Join-Path ([IO.Path]::GetTempPath()) ("bc-policy-" + [guid]::NewGuid().ToString('N'))
$bundle = Join-Path $work 'Backchannel'
$archive = Join-Path $work 'release.zip'
$names = @('Backchannel.exe', 'BackchannelUpdater.exe')

function Assert-Rejected([scriptblock]$Test, [string]$Reason) {
    try { & $Test } catch {
        if ($_.Exception.Message -notlike $Reason) { throw }
        return
    }
    throw "Expected failure matching $Reason"
}

function Test-SignedPolicy {
    # No CA or private key in the test suite. Exercise only policy branching.
    $fixture = @{checks=0; result=0; signatureKind='Authenticode'}
    function Get-AuthenticodeSignature([string]$LiteralPath) {
        if (!(Test-Path -LiteralPath $LiteralPath)) { throw 'Missing fixture' }
        [pscustomobject]@{
            Status = 'Valid'
            SignatureType = $fixture.signatureKind
            SignerCertificate = [pscustomobject]@{ RawData = [byte[]]@(97,98,99) }
        }
    }
    function Test-FakeSignTool {
        if (($args[0..3] -join ' ') -ne 'verify /pa /all /tw') { throw 'Incorrect SignTool arguments' }
        $fixture.checks++
        $global:LASTEXITCODE = $fixture.result
    }
    $pin = 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'
    $signed = @{Archive=$archive; ReleaseRef='v1.2.3'; SignerSha256=$pin; SignToolPath='Test-FakeSignTool'}
    & $verify @signed
    if ($fixture.checks -ne 2) { throw 'Both executables must pass SignTool' }
    $fixture.result = 2
    Assert-Rejected { & $verify @signed } 'SignTool verification failed*'
    $global:LASTEXITCODE = 0
    $signed.SignerSha256 = '0' * 64
    Assert-Rejected { & $verify @signed } 'Unexpected signer*'
    $fixture.signatureKind = 'Catalog'
    Assert-Rejected { & $verify @signed } 'Missing or invalid embedded*'
    Assert-Rejected { & $verify -Archive $archive -ReleaseRef v1.2.3 -ExpectUnsigned } 'Unexpected signature*'
}

New-Item -ItemType Directory -Path $bundle | Out-Null
try {
    foreach ($name in $names) {
        $class = [IO.Path]::GetFileNameWithoutExtension($name)
        $source = @"
using System.Reflection;
[assembly: AssemblyProduct("Backchannel")]
[assembly: AssemblyVersion("1.2.3.0")]
[assembly: AssemblyFileVersion("1.2.3.0")]
public class $class { public static void Main() {} }
"@
        Add-Type -TypeDefinition $source -OutputAssembly (Join-Path $bundle $name) -OutputType ConsoleApplication
    }
    [IO.Compression.ZipFile]::CreateFromDirectory($bundle, $archive, [IO.Compression.CompressionLevel]::Fastest, $true)
    & $verify -Archive $archive -ReleaseRef v1.2.3 -ExpectUnsigned
    Assert-Rejected { & $verify -Archive $archive -ReleaseRef v1.2.4 -ExpectUnsigned } 'Incorrect product*'
    Assert-Rejected {
        & $verify -Archive $archive -ReleaseRef v1.2.3 -SignerSha256 ('0' * 64) -SignToolPath 'missing.exe'
    } 'Missing or invalid embedded*'
    Write-Host 'Checking simulated signed policy with fake certificate and SignTool'
    Test-SignedPolicy
    $zip = [IO.Compression.ZipFile]::Open($archive, [IO.Compression.ZipArchiveMode]::Update)
    try { $null = $zip.CreateEntry('backchannel\BACKCHANNELUPDATER.exe') } finally { $zip.Dispose() }
    Assert-Rejected { & $verify -Archive $archive -ReleaseRef v1.2.3 -ExpectUnsigned } 'Missing or ambiguous*'
    'Windows release policy tests passed'
} finally {
    foreach ($name in $names) { Remove-Item -LiteralPath (Join-Path $bundle $name) -ErrorAction SilentlyContinue }
    Remove-Item -LiteralPath $archive -ErrorAction SilentlyContinue
    [IO.Directory]::Delete($bundle)
    [IO.Directory]::Delete($work)
}
