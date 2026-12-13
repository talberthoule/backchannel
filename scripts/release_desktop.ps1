[CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = "High")]
param(
    [Parameter(Mandatory = $true)]
    [string]$Version
)

. (Join-Path $PSScriptRoot "r2-release-common.ps1")

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Invoke-Checked {
    param(
        [Parameter(Mandatory = $true)][string]$Action,
        [Parameter(Mandatory = $true)][scriptblock]$Command
    )

    $savedErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        $output = @(& $Command 2>&1)
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $savedErrorActionPreference
    }
    $result = @($output | ForEach-Object { $_.ToString() })
    if ($exitCode -ne 0) {
        $details = ($result -join [Environment]::NewLine).Trim()
        if (-not [string]::IsNullOrWhiteSpace($details)) {
            throw "$Action failed$([Environment]::NewLine)$details"
        }
        throw "$Action failed"
    }
    if ($result.Count -gt 0) {
        Write-Output -NoEnumerate $result
    }
}

function Get-AndClearR2Credentials {
    param([Parameter(Mandatory = $true)][string[]]$Names)

    $credentials = @{}
    foreach ($name in $Names) {
        $value = [Environment]::GetEnvironmentVariable($name)
        if ([string]::IsNullOrWhiteSpace($value) -and $name -notin @(
            "CLOUDFLARE_ACCESS_CLIENT_ID", "CLOUDFLARE_ACCESS_CLIENT_SECRET"
        )) {
            throw "Missing required environment variable: $name"
        }
        $credentials[$name] = $value
    }
    foreach ($name in $Names) {
        [Environment]::SetEnvironmentVariable($name, $null)
    }
    return $credentials
}

function Invoke-WithR2Credentials {
    param(
        [Parameter(Mandatory = $true)][hashtable]$Credentials,
        [Parameter(Mandatory = $true)][scriptblock]$Command
    )

    $previous = @{}
    foreach ($name in $Credentials.Keys) {
        $previous[$name] = [Environment]::GetEnvironmentVariable($name)
        [Environment]::SetEnvironmentVariable($name, $Credentials[$name])
    }
    try {
        return & $Command
    } finally {
        foreach ($name in $Credentials.Keys) {
            [Environment]::SetEnvironmentVariable($name, $previous[$name])
        }
    }
}

function Test-ExactProperties {
    param(
        [object]$Value,
        [string[]]$Names
    )

    if ($null -eq $Value -or $Value -isnot [pscustomobject]) {
        return $false
    }
    $actual = @($Value.PSObject.Properties.Name | Sort-Object)
    $expected = @($Names | Sort-Object)
    return @(Compare-Object $actual $expected).Count -eq 0
}

function Read-ReleaseJson {
    param([Parameter(Mandatory = $true)][string]$Path)

    $text = Get-Content -Raw -LiteralPath $Path
    if ((Get-Command ConvertFrom-Json).Parameters.ContainsKey("DateKind")) {
        return $text | ConvertFrom-Json -DateKind String
    }
    return $text | ConvertFrom-Json
}

function Resolve-ReleaseTag {
    param(
        [Parameter(Mandatory = $true)][string]$Version,
        [Parameter(Mandatory = $true)][string]$Git
    )

    if ($Version -notmatch '^(?=.{2,32}$)v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$') {
        throw "Version must be a canonical vX.Y.Z tag"
    }
    $type = (Invoke-Checked "Reading release tag type" { & $Git cat-file -t $Version })[-1].Trim()
    if ($type -ne "tag") {
        throw "Release ref must be an annotated tag: $Version"
    }
    $tagObject = (Invoke-Checked "Resolving release tag object" { & $Git rev-parse $Version })[-1].Trim()
    $commit = (Invoke-Checked "Resolving release commit" { & $Git rev-parse "$Version^{commit}" })[-1].Trim()
    if ($tagObject -notmatch '^[0-9a-f]{40}$' -or $commit -notmatch '^[0-9a-f]{40}$') {
        throw "Release tag did not resolve to canonical Git object IDs"
    }

    $remote = @{}
    $remoteLines = Invoke-Checked "Reading remote release tag" {
        & $Git ls-remote origin "refs/tags/$Version" "refs/tags/$Version^{}"
    }
    foreach ($line in $remoteLines) {
        $parts = $line -split "`t", 2
        if ($parts.Count -eq 2) {
            $remote[$parts[1]] = $parts[0]
        }
    }
    if ($remote["refs/tags/$Version"] -cne $tagObject -or
        $remote["refs/tags/$Version^{}"] -cne $commit) {
        throw "Local and remote release tags do not match"
    }

    $taggerDate = (Invoke-Checked "Reading annotated tag timestamp" {
        & $Git for-each-ref "--format=%(taggerdate:iso-strict)" "refs/tags/$Version"
    })[-1].Trim()
    try {
        $timestamp = [DateTimeOffset]::Parse(
            $taggerDate,
            [Globalization.CultureInfo]::InvariantCulture
        ).ToUniversalTime().ToString(
            "yyyy-MM-dd'T'HH:mm:ss'Z'",
            [Globalization.CultureInfo]::InvariantCulture
        )
    } catch {
        throw "Annotated tag timestamp is invalid"
    }
    return [pscustomobject]@{
        Version = $Version
        Commit = $commit
        PublishedAt = $timestamp
        TagObject = $tagObject
    }
}

function Get-ReleasePublicationState {
    param(
        [Parameter(Mandatory = $true)][string]$Version,
        [Parameter(Mandatory = $true)][string]$Commit,
        [Parameter(Mandatory = $true)][string]$PublishedAt,
        [Parameter(Mandatory = $true)][string]$Bucket,
        [Parameter(Mandatory = $true)][string]$Client
    )

    $platforms = [ordered]@{
        "windows-x64" = @("Windows x64", "Backchannel-windows-x64.zip", "application/zip")
        "linux-x64" = @("Linux x64", "Backchannel-linux-x64.tar.gz", "application/gzip")
        "macos-arm64" = @("macOS arm64", "Backchannel-macos-arm64.zip", "application/zip")
    }
    $state = [ordered]@{}
    foreach ($platformId in $platforms.Keys) {
        $state[$platformId] = "Pending"
    }

    $tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
    $temporary = Join-Path $tempRoot ("backchannel-release-preflight-" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $temporary | Out-Null
    try {
        $identityPath = Join-Path $temporary "release.json"
        $identityResult = Invoke-R2Object -Client $Client -Arguments @(
            "get", "--bucket", $Bucket,
            "--key", "releases/$Version/release.json",
            "--output", $identityPath
        )
        $identityExists = $identityResult.Code -eq 0
        if ($identityResult.Code -notin @(0, 44)) {
            throw "Reading release identity failed: $($identityResult.Output)"
        }
        if ($identityExists) {
            try {
                $identity = Read-ReleaseJson $identityPath
            } catch {
                throw "Existing release identity is invalid"
            }
            if (-not (Test-ExactProperties $identity @("commit", "published_at", "version")) -or
                $identity.version -cne $Version -or
                $identity.commit -cne $Commit -or
                $identity.published_at -cne $PublishedAt) {
                throw "Existing release identity conflicts with the annotated tag"
            }
        }

        foreach ($platformId in $platforms.Keys) {
            $platformPath = Join-Path $temporary "$platformId.json"
            $result = Invoke-R2Object -Client $Client -Arguments @(
                "get", "--bucket", $Bucket,
                "--key", "releases/$Version/platforms/$platformId.json",
                "--output", $platformPath
            )
            if ($result.Code -eq 44) {
                continue
            }
            if ($result.Code -ne 0) {
                throw "Reading $platformId metadata failed: $($result.Output)"
            }
            if (-not $identityExists) {
                $state[$platformId] = "Failed"
                Write-Warning "$platformId has platform metadata without release identity"
                continue
            }
            try {
                $manifest = Read-ReleaseJson $platformPath
                $asset = $manifest.asset
                $update = $manifest.update
                $trusted = $platforms[$platformId]
                $valid = (Test-ExactProperties $manifest @(
                        "asset", "commit", "published_at", "release_notes", "update", "version"
                    )) -and
                    (Test-ExactProperties $asset @(
                        "content_type", "filename", "id", "key", "platform", "sha256", "size"
                    )) -and
                    (Test-ExactProperties $update @("key_id", "schema", "signature")) -and
                    $manifest.version -ceq $Version -and
                    $manifest.commit -ceq $Commit -and
                    $manifest.published_at -ceq $PublishedAt -and
                    $manifest.release_notes -is [string] -and
                    -not [string]::IsNullOrEmpty($manifest.release_notes) -and
                    $asset.id -ceq $platformId -and
                    $asset.platform -ceq $trusted[0] -and
                    $asset.filename -ceq $trusted[1] -and
                    $asset.key -ceq "releases/$Version/$($trusted[1])" -and
                    $asset.content_type -ceq $trusted[2] -and
                    $asset.sha256 -is [string] -and
                    $asset.sha256 -cmatch '^[0-9a-f]{64}$' -and
                    $asset.size -is [ValueType] -and
                    [long]$asset.size -gt 0 -and
                    [double]$asset.size -eq [long]$asset.size -and
                    $update.key_id -is [string] -and
                    $update.key_id -cmatch '^[a-z0-9][a-z0-9-]{0,39}$' -and
                    $update.schema -is [ValueType] -and
                    [long]$update.schema -eq 1 -and
                    [double]$update.schema -eq [long]$update.schema -and
                    $update.signature -is [string] -and
                    $update.signature -cmatch '^[A-Za-z0-9_-]{86}$'
            } catch {
                $valid = $false
            }
            if ($valid) {
                $state[$platformId] = "Completed"
            } else {
                $state[$platformId] = "Failed"
                Write-Warning "$platformId metadata is invalid or conflicts with the release"
            }
        }
        return $state
    } finally {
        $resolved = [IO.Path]::GetFullPath($temporary)
        if (-not $resolved.StartsWith($tempRoot, [StringComparison]::OrdinalIgnoreCase)) {
            throw "Refusing preflight cleanup outside the temporary root"
        }
        if (Test-Path -LiteralPath $resolved) {
            Remove-Item -LiteralPath $resolved -Recurse -Force
        }
    }
}

function Invoke-GhJson {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)

    $savedErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        $records = @(& $script:Gh @Arguments 2>&1)
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $savedErrorActionPreference
    }
    if ($exitCode -ne 0) {
        throw "GitHub CLI request failed"
    }
    $text = (($records | ForEach-Object { $_.ToString() }) -join [Environment]::NewLine).Trim()
    if ([string]::IsNullOrWhiteSpace($text)) {
        return $null
    }
    try {
        $parsed = $text | ConvertFrom-Json
    } catch {
        throw "GitHub CLI returned invalid JSON"
    }
    if ($parsed -is [array]) {
        foreach ($item in $parsed) {
            Write-Output $item
        }
        return
    }
    return $parsed
}

function Resolve-RequiredApplication {
    param([string]$Name)
    $command = Get-Command $Name -CommandType Application -ErrorAction SilentlyContinue
    if ($null -eq $command) {
        throw "Required application is missing: $Name"
    }
    return @($command)[0].Source
}

function Get-PendingPlatforms {
    param([Parameter(Mandatory = $true)][hashtable]$State)

    foreach ($platformId in @("windows-x64", "linux-x64", "macos-arm64")) {
        if ($State[$platformId] -ceq "Pending") {
            $platformId
        } elseif ($State[$platformId] -cnotin @("Completed", "Failed")) {
            throw "Invalid preflight state for $platformId"
        }
    }
}

function Start-HostedRelease {
    param(
        [Parameter(Mandatory = $true)][string]$Version,
        [Parameter(Mandatory = $true)][string]$Commit,
        [Parameter(Mandatory = $true)][string]$Head,
        [Parameter(Mandatory = $true)][string[]]$Platforms
    )

    $selection = $Platforms -join " "
    $dispatchTime = [DateTimeOffset]::UtcNow
    $dispatchCorrelation = [guid]::NewGuid().ToString("N")
    $expectedDisplayTitle = "Desktop release $Version ($dispatchCorrelation)"
    Invoke-Checked "Dispatching desktop release" {
        & $script:Gh workflow run desktop-release.yml --ref master `
            -f "release_ref=$Version" -f "expected_commit=$Commit" `
            -f "correlation_id=$dispatchCorrelation" -f "platforms=$selection" -f "mode=publish"
    } | Out-Null
    foreach ($attempt in 1..60) {
        $runs = @(Invoke-GhJson -Arguments @(
            "run", "list", "--workflow", "desktop-release.yml",
            "--event", "workflow_dispatch", "--limit", "50",
            "--json", "databaseId,headSha,createdAt,status,displayTitle"
        ))
        $matchingRuns = @($runs | Where-Object {
            $_.headSha -ceq $Head -and
            $_.displayTitle -ceq $expectedDisplayTitle -and
            [DateTimeOffset]::Parse($_.createdAt) -ge $dispatchTime.AddSeconds(-5)
        })
        if ($matchingRuns.Count -eq 1) {
            return [long]$matchingRuns[0].databaseId
        }
        if ($matchingRuns.Count -gt 1) { throw "Ambiguous desktop workflow run" }
        Start-Sleep -Seconds 2
    }
    throw "Unable to identify the dispatched run. Check Actions before retrying."
}

$r2CredentialNames = @(
    "CLOUDFLARE_ACCOUNT_ID", "R2_ACCESS_KEY_ID",
    "R2_SECRET_ACCESS_KEY", "R2_RELEASES_BUCKET"
)
$releaseCredentialNames = @($r2CredentialNames) + @(
    "CLOUDFLARE_ACCESS_CLIENT_ID", "CLOUDFLARE_ACCESS_CLIENT_SECRET"
)
$releaseCredentials = $null
$hasNativeErrorPreference = Test-Path Variable:PSNativeCommandUseErrorActionPreference
if ($hasNativeErrorPreference) {
    $savedNativeErrorPreference = $PSNativeCommandUseErrorActionPreference
}
try {
if ($hasNativeErrorPreference) {
    $PSNativeCommandUseErrorActionPreference = $false
}
$releaseCredentials = Get-AndClearR2Credentials -Names $releaseCredentialNames
$r2Credentials = @{}
foreach ($name in $r2CredentialNames) {
    $r2Credentials[$name] = $releaseCredentials[$name]
}
$repoRoot = Split-Path -Parent $PSScriptRoot
$script:Git = Resolve-RequiredApplication "git"
$script:Gh = Resolve-RequiredApplication "gh"
$script:Node = Resolve-RequiredApplication "node"

Push-Location $repoRoot
$failures = [Collections.Generic.List[string]]::new()
$runUrls = [Collections.Generic.List[string]]::new()
try {
    if ((Invoke-Checked "Reading current branch" { & $script:Git branch --show-current })[-1].Trim() -cne "master") {
        throw "Release coordinator must run from master"
    }
    if (@(Invoke-Checked "Checking working tree" { & $script:Git status --porcelain }).Count -ne 0) {
        throw "Release coordinator requires a clean working tree"
    }
    Invoke-Checked "Fetching release refs" { & $script:Git fetch origin master --tags } | Out-Null
    $head = (Invoke-Checked "Resolving controller commit" { & $script:Git rev-parse HEAD })[-1].Trim()
    $remoteMaster = (Invoke-Checked "Resolving remote master" { & $script:Git rev-parse origin/master })[-1].Trim()
    if ($head -cne $remoteMaster) {
        throw "Local master is not synchronized with origin/master"
    }
    Invoke-Checked "Checking GitHub authentication" { & $script:Gh auth status } | Out-Null
    $repository = (Invoke-GhJson -Arguments @("repo", "view", "--json", "nameWithOwner")).nameWithOwner
    if ($repository -notmatch '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$') {
        throw "GitHub repository identity is invalid"
    }
    $nodeVersion = (Invoke-Checked "Reading Node.js version" { & $script:Node --version })[-1].Trim()
    if ($nodeVersion -notmatch '^v(?<major>[0-9]+)\.' -or [int]$Matches.major -ne 24) {
        throw "Node.js 24.x is required"
    }
    $tag = Resolve-ReleaseTag -Version $Version -Git $script:Git
    $r2Client = Join-Path $repoRoot "scripts\r2-object.mjs"
    foreach ($path in @($r2Client, (Join-Path $repoRoot ".github/workflows/desktop-release.yml"))) {
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
            throw "Required release file is missing: $path"
        }
    }
    $notes = Join-Path $repoRoot ".github/release-notes/$Version.md"
    if (-not (Test-Path -LiteralPath $notes -PathType Leaf)) {
        throw "Release notes file is missing: $notes"
    }
    $state = Invoke-WithR2Credentials -Credentials $r2Credentials -Command {
        Get-ReleasePublicationState `
            -Version $Version -Commit $tag.Commit -PublishedAt $tag.PublishedAt `
            -Bucket $env:R2_RELEASES_BUCKET -Client $r2Client
    }

    if (-not $PSCmdlet.ShouldProcess($Version, "Dispatch hosted release platforms and update GitHub release notes")) {
        return
    }

    $pending = @(Get-PendingPlatforms -State $state)
    $after = $state
    if ($pending.Count -gt 0) {
        $runId = Start-HostedRelease -Version $Version -Commit $tag.Commit -Head $head -Platforms $pending
        $runUrls.Add("https://github.com/$repository/actions/runs/$runId")
        Write-Host "Watching $($runUrls[0])"
        try {
            Invoke-Checked "Waiting for desktop release" {
                & $script:Gh run watch $runId --exit-status
            } | Out-Null
        } catch {
            # A failed sibling or cache cleanup does not undo an immutable publish.
            Write-Warning "Workflow watch failed. Checking each platform against storage."
        }
        $after = Invoke-WithR2Credentials -Credentials $r2Credentials -Command {
            Get-ReleasePublicationState `
                -Version $Version -Commit $tag.Commit -PublishedAt $tag.PublishedAt `
                -Bucket $env:R2_RELEASES_BUCKET -Client $r2Client
        }
    }
    foreach ($platformId in @("windows-x64", "linux-x64", "macos-arm64")) {
        if ($after[$platformId] -cne "Completed") { $failures.Add($platformId) }
    }

    # State the outcome per platform before anything else can muddy it. The
    # exit code alone proved too fragile to read a release by (ALP-268), and an
    # operator deciding whether to re-run needs to know which platforms are
    # already published against immutable objects.
    $failedPlatforms = $failures | Select-Object -Unique
    Write-Host ""
    Write-Host "Desktop release $Version"
    foreach ($platformId in @("windows-x64", "linux-x64", "macos-arm64")) {
        $outcome = if ($failedPlatforms -contains $platformId) {
            "FAILED"
        } elseif ($state[$platformId] -eq "Completed") {
            "already published before this run"
        } else {
            "published"
        }
        Write-Host ("  {0,-13} {1}" -f $platformId, $outcome)
    }
    if ($runUrls.Count -gt 0) {
        Write-Host "  runs: $($runUrls -join ', ')"
    }
    Write-Host ""

    if ($failures.Count -gt 0) {
        $details = $failedPlatforms -join ", "
        $urls = if ($runUrls.Count -gt 0) { "; runs: " + ($runUrls -join ", ") } else { "" }
        throw "Desktop release is incomplete: $details$urls"
    }
    $savedErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        & $script:Gh release view $Version --json tagName *> $null
        $releaseExists = $LASTEXITCODE -eq 0
    } finally {
        $ErrorActionPreference = $savedErrorActionPreference
    }
    if ($releaseExists) {
        Invoke-Checked "Updating GitHub release notes" {
            & $script:Gh release edit $Version --notes-file $notes
        } | Out-Null
    } else {
        Invoke-Checked "Creating GitHub release notes" {
            & $script:Gh release create $Version --title "Backchannel $Version" --notes-file $notes
        } | Out-Null
    }

} finally {
    Pop-Location
}
} finally {
    if ($null -ne $releaseCredentials) {
        foreach ($name in $releaseCredentials.Keys) {
            [Environment]::SetEnvironmentVariable($name, $releaseCredentials[$name])
        }
    }
    if ($hasNativeErrorPreference) {
        $PSNativeCommandUseErrorActionPreference = $savedNativeErrorPreference
    }
}
