$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

function Assert-True {
    param([bool]$Condition, [string]$Message)
    if (-not $Condition) {
        throw $Message
    }
}

$coordinator = Join-Path (Split-Path -Parent $PSScriptRoot) "release_desktop.ps1"
Assert-True (Test-Path -LiteralPath $coordinator -PathType Leaf) `
    "Release coordinator file is missing"
$tokens = $null
$errors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile(
    $coordinator,
    [ref]$tokens,
    [ref]$errors
)
Assert-True ($errors.Count -eq 0) "Release coordinator did not parse"

$requiredFunctions = @(
    "Invoke-Checked",
    "Get-AndClearR2Credentials",
    "Invoke-WithR2Credentials",
    "Test-ExactProperties",
    "Read-ReleaseJson",
    "Resolve-ReleaseTag",
    "Get-ReleasePublicationState",
    "Invoke-GhJson",
    "Get-PendingPlatforms",
    "Start-HostedRelease"
)
$definitions = @{}
foreach ($name in $requiredFunctions) {
    $definition = $ast.Find(
        {
            param($node)
            $node -is [Management.Automation.Language.FunctionDefinitionAst] -and
                $node.Name -eq $name
        },
        $true
    )
    Assert-True ($null -ne $definition) "Missing function: $name"
    $definitions[$name] = $definition.Extent.Text
}

. ([scriptblock]::Create($definitions["Invoke-Checked"]))
$singleOutput = Invoke-Checked "single output" {
    $global:LASTEXITCODE = 0
    "master"
}
Assert-True ($singleOutput -is [array]) `
    "Single command output collapsed to a scalar"
Assert-True ($singleOutput[-1] -eq "master") `
    "Single command output was not preserved"
$emptyOutput = @(Invoke-Checked "empty output" {
    $global:LASTEXITCODE = 0
})
Assert-True ($emptyOutput.Count -eq 0) `
    "Empty command output gained a synthetic element"
$stderrOutput = Invoke-Checked "successful stderr" {
    & powershell -NoProfile -Command `
        "[Console]::Error.WriteLine('native progress'); exit 0"
}
Assert-True ($stderrOutput[-1] -eq "native progress") `
    "Successful native stderr output was not captured"
$failureMessage = ""
try {
    Invoke-Checked "diagnostic command" {
        & powershell -NoProfile -Command `
            "[Console]::Error.WriteLine('visible failure detail'); exit 7"
    }
} catch {
    $failureMessage = $_.Exception.Message
}
Assert-True ($failureMessage.Contains("visible failure detail")) `
    "Invoke-Checked must preserve failed command output"

. ([scriptblock]::Create($definitions["Invoke-GhJson"]))
$script:Gh = {
    $global:LASTEXITCODE = 0
    '[{"total_count":0,"artifacts":[]}]'
}
$ghPages = @(Invoke-GhJson -Arguments @("ignored"))
Assert-True ($ghPages.Count -eq 1) "GitHub page count changed"
Assert-True ($ghPages[0] -isnot [array]) `
    "GitHub JSON pages retained an extra array layer"
Assert-True ($ghPages[0].PSObject.Properties.Name -contains "artifacts") `
    "GitHub artifact page lost its artifacts property"

. ([scriptblock]::Create($definitions["Get-AndClearR2Credentials"]))
. ([scriptblock]::Create($definitions["Invoke-WithR2Credentials"]))
$credentialNames = @(
    "CLOUDFLARE_ACCOUNT_ID", "R2_ACCESS_KEY_ID",
    "R2_SECRET_ACCESS_KEY", "R2_RELEASES_BUCKET",
    "CLOUDFLARE_ACCESS_CLIENT_ID", "CLOUDFLARE_ACCESS_CLIENT_SECRET"
)
$oldCredentials = @{}
try {
    foreach ($name in $credentialNames) {
        $oldCredentials[$name] = [Environment]::GetEnvironmentVariable($name)
        [Environment]::SetEnvironmentVariable($name, "test-$name")
    }
    $credentials = Get-AndClearR2Credentials -Names $credentialNames
    foreach ($name in $credentialNames) {
        Assert-True ([string]::IsNullOrEmpty(
            [Environment]::GetEnvironmentVariable($name)
        )) "Credential was not cleared from the build environment: $name"
    }
    $childResult = & powershell -NoProfile -Command `
        "if ([string]::IsNullOrEmpty([Environment]::GetEnvironmentVariable('R2_SECRET_ACCESS_KEY')) -and [string]::IsNullOrEmpty([Environment]::GetEnvironmentVariable('CLOUDFLARE_ACCESS_CLIENT_ID')) -and [string]::IsNullOrEmpty([Environment]::GetEnvironmentVariable('CLOUDFLARE_ACCESS_CLIENT_SECRET'))) { 'absent' } else { 'present' }"
    Assert-True ($childResult -eq "absent") "A build child inherited release credentials"
    $inside = @(Invoke-WithR2Credentials -Credentials $credentials -Command {
        [Environment]::GetEnvironmentVariable("CLOUDFLARE_ACCOUNT_ID")
        [Environment]::GetEnvironmentVariable("R2_ACCESS_KEY_ID")
        [Environment]::GetEnvironmentVariable("R2_SECRET_ACCESS_KEY")
        [Environment]::GetEnvironmentVariable("R2_RELEASES_BUCKET")
        [Environment]::GetEnvironmentVariable("CLOUDFLARE_ACCESS_CLIENT_ID")
        [Environment]::GetEnvironmentVariable("CLOUDFLARE_ACCESS_CLIENT_SECRET")
    })
    for ($index = 0; $index -lt $credentialNames.Count; $index++) {
        Assert-True ($inside[$index] -eq "test-$($credentialNames[$index])") `
            "Publication did not receive scoped credential: $($credentialNames[$index])"
    }
    $threw = $false
    try {
        Invoke-WithR2Credentials -Credentials $credentials -Command {
            throw "simulated publication failure"
        }
    } catch {
        $threw = $_.Exception.Message.Contains("simulated publication failure")
    }
    Assert-True $threw "Scoped publication failure did not propagate"
    foreach ($name in $credentialNames) {
        Assert-True ([string]::IsNullOrEmpty(
            [Environment]::GetEnvironmentVariable($name)
        )) "Publication failure left a release credential in the environment: $name"
    }
} finally {
    foreach ($name in $credentialNames) {
        [Environment]::SetEnvironmentVariable($name, $oldCredentials[$name])
    }
}

$source = [IO.File]::ReadAllText($coordinator)
$gitignore = [IO.File]::ReadAllText(
    (Join-Path (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)) ".gitignore")
)
Assert-True $gitignore.Contains("release-assets/") `
    "Versioned local release assets are not ignored"
foreach ($value in @(
    "SupportsShouldProcess",
    "^{commit}", "taggerdate", "workflow run desktop-release.yml",
    "correlation_id", "displayTitle", "run watch", "release view", "finally"
)) {
    Assert-True $source.Contains($value) "Coordinator is missing contract text: $value"
}
foreach ($forbidden in @("worktree add", "Build-WindowsRelease", "Build-LinuxRelease",
        "publish_release_platform.ps1", "docker.exe", "npm.cmd", "python.exe")) {
    Assert-True (-not $source.Contains($forbidden)) "Coordinator still uses local build path: $forbidden"
}
Assert-True ([regex]::Matches($source, 'Invoke-WithR2Credentials -Credentials \$r2Credentials').Count -eq 2) `
    "R2-only credentials must be scoped to preflight and final readback"
Assert-True (-not $source.Contains('Invoke-WithR2Credentials -Credentials $releaseCredentials')) `
    "Signing credentials reached a coordinator subprocess"
Assert-True ($source.IndexOf('run watch') -lt $source.IndexOf('$after = Invoke-WithR2Credentials')) `
    "Must recheck immutable storage after the workflow"
Assert-True ($source.IndexOf('throw "Desktop release is incomplete') -lt $source.IndexOf('release create')) `
    "Must not announce an incomplete release"
. ([scriptblock]::Create($definitions["Get-PendingPlatforms"]))
. ([scriptblock]::Create($definitions["Start-HostedRelease"]))
$probe = @{ "macos-arm64" = "Pending"; "linux-x64" = "Pending"; "windows-x64" = "Pending" }
$pending = @(Get-PendingPlatforms -State $probe)
Assert-True (($pending -join " ") -ceq "windows-x64 linux-x64 macos-arm64") "Wrong fresh release selection"
$script:dispatchCount = 0
$script:Gh = {
    $global:LASTEXITCODE = 0
    if ($args[0] -eq "workflow") {
        $script:dispatchCount++
        Assert-True ($args -ccontains "mode=publish") "Coordinator must opt in to publication"
        $script:selection = @($args | Where-Object { $_ -like "platforms=*" })[0]
        $script:correlation = @($args | Where-Object { $_ -like "correlation_id=*" })[0].Split("=")[1]
        return
    }
    $now = [DateTimeOffset]::UtcNow.ToString("o")
    $title = "Desktop release v1.2.3 ($script:correlation)"
    $runs = @(
        @{ databaseId=11; headSha="different"; displayTitle=$title; createdAt=$now }
        @{ databaseId=12; headSha="expected"; displayTitle="unrelated"; createdAt=$now }
        @{ databaseId=13; headSha="expected"; displayTitle=$title; createdAt=$now }
    )
    ConvertTo-Json -InputObject $runs -Compress
}
$run = Start-HostedRelease -Version v1.2.3 -Commit ("a" * 40) -Head expected -Platforms $pending
Assert-True ($run -eq 13 -and $script:dispatchCount -eq 1) "Wrong correlation or duplicate dispatch"
Assert-True ($script:selection -ceq "platforms=windows-x64 linux-x64 macos-arm64") "Wrong dispatch input"
$probe["linux-x64"] = "Failed"
$probe["macos-arm64"] = "Completed"
Assert-True ((@(Get-PendingPlatforms -State $probe) -join " ") -ceq "windows-x64") "Retry included immutable siblings"
$probe["windows-x64"] = "Completed"
Assert-True (@(Get-PendingPlatforms -State $probe).Count -eq 0) "Nothing eligible for retry"
$probe.Remove("windows-x64")
$invalid = $false
try { Get-PendingPlatforms -State $probe } catch { $invalid = $true }
Assert-True $invalid "Incomplete preflight metadata did not fail closed"

. ([scriptblock]::Create($definitions["Test-ExactProperties"]))
. ([scriptblock]::Create($definitions["Read-ReleaseJson"]))
. ([scriptblock]::Create($definitions["Get-ReleasePublicationState"]))

$script:R2Objects = @{}
function Invoke-R2Object {
    param(
        [Parameter(Mandatory = $true)][string]$Client,
        [Parameter(Mandatory = $true)][string[]]$Arguments
    )
    $keyIndex = [Array]::IndexOf($Arguments, "--key")
    $outputIndex = [Array]::IndexOf($Arguments, "--output")
    Assert-True ($Arguments[0] -eq "get") "Preflight issued a non-read R2 operation"
    Assert-True ($keyIndex -ge 0 -and $outputIndex -ge 0) "Preflight omitted key or output"
    $key = $Arguments[$keyIndex + 1]
    if (-not $script:R2Objects.ContainsKey($key)) {
        return [pscustomobject]@{ Code = 44; Output = "missing"; Data = $null }
    }
    [IO.File]::WriteAllText($Arguments[$outputIndex + 1], $script:R2Objects[$key])
    return [pscustomobject]@{ Code = 0; Output = '{}'; Data = [pscustomobject]@{} }
}

$version = "v1.2.3"
$commit = "0123456789abcdef0123456789abcdef01234567"
$publishedAt = "2026-07-15T18:00:00Z"
$state = Get-ReleasePublicationState `
    -Version $version -Commit $commit -PublishedAt $publishedAt `
    -Bucket "test-bucket" -Client "ignored.mjs"
foreach ($platformId in @("windows-x64", "linux-x64", "macos-arm64")) {
    Assert-True ($state[$platformId] -eq "Pending") "Missing release was not pending: $platformId"
}

$script:R2Objects["releases/$version/release.json"] = @"
{"commit":"$commit","published_at":"$publishedAt","version":"$version"}
"@
$script:R2Objects["releases/$version/platforms/windows-x64.json"] = @"
{"asset":{"content_type":"application/zip","filename":"Backchannel-windows-x64.zip","id":"windows-x64","key":"releases/$version/Backchannel-windows-x64.zip","platform":"Windows x64","sha256":"$("a" * 64)","size":10},"commit":"$commit","published_at":"$publishedAt","release_notes":"test notes","update":{"key_id":"ed25519-2026-07","schema":1,"signature":"$("A" * 86)"},"version":"$version"}
"@
$state = Get-ReleasePublicationState `
    -Version $version -Commit $commit -PublishedAt $publishedAt `
    -Bucket "test-bucket" -Client "ignored.mjs"
Assert-True ($state["windows-x64"] -eq "Completed") "Valid Windows metadata was not completed"
Assert-True ($state["linux-x64"] -eq "Pending") "Missing Linux metadata was not pending"

$script:R2Objects["releases/$version/platforms/macos-arm64.json"] = @"
{"asset":{"content_type":"application/zip","filename":"Backchannel-macos-arm64.zip","id":"macos-arm64","key":"releases/$version/Backchannel-macos-arm64.zip","platform":"macOS arm64","sha256":"$("c" * 64)","size":10},"commit":"$commit","published_at":"$publishedAt","release_notes":"test notes","update":{"extra":true,"key_id":"ed25519-2026-07","schema":1,"signature":"$("A" * 86)"},"version":"$version"}
"@
$state = Get-ReleasePublicationState `
    -Version $version -Commit $commit -PublishedAt $publishedAt `
    -Bucket "test-bucket" -Client "ignored.mjs"
Assert-True ($state["macos-arm64"] -eq "Failed") `
    "Non-canonical signed platform metadata was treated as completed"
$script:R2Objects.Remove("releases/$version/platforms/macos-arm64.json")

$script:R2Objects["releases/$version/platforms/linux-x64.json"] = @"
{"asset":{"content_type":"application/gzip","filename":"wrong.tar.gz","id":"linux-x64","key":"releases/$version/Backchannel-linux-x64.tar.gz","platform":"Linux x64","sha256":"$("b" * 64)","size":10},"commit":"$commit","published_at":"$publishedAt","release_notes":"test notes","update":{"key_id":"ed25519-2026-07","schema":1,"signature":"$("A" * 86)"},"version":"$version"}
"@
$state = Get-ReleasePublicationState `
    -Version $version -Commit $commit -PublishedAt $publishedAt `
    -Bucket "test-bucket" -Client "ignored.mjs"
Assert-True ($state["windows-x64"] -eq "Completed") "Invalid sibling hid valid Windows"
Assert-True ($state["linux-x64"] -eq "Failed") "Invalid Linux metadata did not fail"

$script:R2Objects["releases/$version/release.json"] = @"
{"commit":"$("f" * 40)","published_at":"$publishedAt","version":"$version"}
"@
$identityConflict = $false
try {
    $null = Get-ReleasePublicationState `
        -Version $version -Commit $commit -PublishedAt $publishedAt `
        -Bucket "test-bucket" -Client "ignored.mjs"
} catch {
    $identityConflict = $_.Exception.Message.Contains("release identity")
}
Assert-True $identityConflict "Conflicting release identity did not stop preflight"

$script:R2Objects.Remove("releases/$version/release.json")
$script:R2Objects.Remove("releases/$version/platforms/linux-x64.json")
$state = Get-ReleasePublicationState `
    -Version $version -Commit $commit -PublishedAt $publishedAt `
    -Bucket "test-bucket" -Client "ignored.mjs"
Assert-True ($state["windows-x64"] -eq "Failed") `
    "Platform metadata without release identity did not fail"

# The outcome has to be readable without decoding an exit code at all.
foreach ($platformId in @("windows-x64", "linux-x64", "macos-arm64")) {
    Assert-True $source.Contains($platformId) "Summary is missing platform: $platformId"
}
Assert-True $source.Contains('"already published before this run"') `
    "Summary does not distinguish a skipped platform from a newly published one"
Assert-True ($source.IndexOf('Write-Host "Desktop release $Version"') -lt
    $source.IndexOf('throw "Desktop release is incomplete')) `
    "Per-platform summary must print before the incomplete-release throw"

# The documented invocation must actually bind -Confirm. `powershell -File`
# passes arguments as strings, so the switch never binds and the run dies on
# a type conversion before doing any work.
$releasingDoc = Get-Content -LiteralPath (
    Join-Path $PSScriptRoot "..\..\docs\releasing.md"
) -Raw
Assert-True $releasingDoc.Contains('& ./scripts/release_desktop.ps1 -Version vX.Y.Z -Confirm:$false') `
    "docs/releasing.md lost the working call-operator invocation"
Assert-True (-not ($releasingDoc -match
    '-File scripts/release_desktop\.ps1[^\r\n]*-Confirm')) `
    "docs/releasing.md documents a -File invocation that cannot bind -Confirm"

Write-Output "Desktop release coordinator contracts: OK"
