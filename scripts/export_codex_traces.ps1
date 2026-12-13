#Requires -Version 5.1
<#
.SYNOPSIS
Lists Codex rollouts for this checkout or stages explicitly selected, closed sessions.
.DESCRIPTION
Run without -SessionId to list matching rollout metadata without copying anything.
Use -ConfirmClosed only after closing each selected conversation or exiting its CLI.
Codex turn completion does not establish that a conversation is closed. The script
also rejects IDs reported as active by the calling Codex process.

Review each staged copy for credentials, private data, and unrelated history.
Redact staged copies only, keep their JSONL structure, and record omissions in log.txt.
An existing staged copy is preserved so re-running the export retains any redactions.
.EXAMPLE
.\scripts\export_codex_traces.ps1
.EXAMPLE
.\scripts\export_codex_traces.ps1 -SessionId 'SESSION-ID-FROM-LISTING' -ConfirmClosed
#>
[CmdletBinding()]
param(
    [string] $SessionsDirectory,

    [ValidatePattern('^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$')]
    [string[]] $SessionId,

    [switch] $ConfirmClosed
)

$ErrorActionPreference = 'Stop'
$repoRoot = (Get-Item -LiteralPath (Split-Path -Parent $PSScriptRoot)).FullName
$checkoutPrefix = $repoRoot + [IO.Path]::DirectorySeparatorChar

if (-not $SessionsDirectory) {
    $codexDirectory = $env:CODEX_HOME
    if (-not $codexDirectory) { $codexDirectory = Join-Path $env:USERPROFILE '.codex' }
    $SessionsDirectory = Join-Path $codexDirectory 'sessions'
}
if (-not (Test-Path -LiteralPath $SessionsDirectory -PathType Container)) {
    throw "Codex session directory was not found: $SessionsDirectory"
}
$sessionsRoot = (Get-Item -LiteralPath $SessionsDirectory).FullName

$activeIds = @($env:CODEX_THREAD_ID, $env:CODEX_SESSION_ID)
foreach ($id in $SessionId) {
    if ($id -in $activeIds) { throw "Session $id is active in the calling Codex process. Close it before exporting." }
}
if ($SessionId -and -not $ConfirmClosed) {
    throw 'Close the selected conversations or exit their CLI, then use -ConfirmClosed to stage them.'
}
if ($ConfirmClosed -and -not $SessionId) { throw 'Supply the specific completed IDs with -SessionId.' }

$unreadable = 0
$candidates = @(foreach ($file in (Get-ChildItem -LiteralPath $sessionsRoot -File -Recurse -Filter 'rollout-*.jsonl')) {
    if ($file.Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }
    try {
        $firstLine = Get-Content -LiteralPath $file.FullName -Encoding UTF8 -TotalCount 1
        $record = $firstLine | ConvertFrom-Json
        $metadata = $record.payload
        if ($record.type -ne 'session_meta' -or -not $metadata.cwd -or -not $metadata.id -or
            -not $file.Name.EndsWith("-$($metadata.id).jsonl", [StringComparison]::OrdinalIgnoreCase)) {
            $unreadable++
            continue
        }
        $checkout = [IO.Path]::GetFullPath($metadata.cwd).TrimEnd([char[]] '\/')
    } catch {
        $unreadable++
        continue
    }
    if ($checkout -ne $repoRoot -and -not $checkout.StartsWith($checkoutPrefix, [StringComparison]::OrdinalIgnoreCase)) {
        continue
    }
    [pscustomobject]@{
        SessionId = $metadata.id
        StartedAt = $metadata.timestamp
        CurrentSession = $metadata.id -in $activeIds
        Rollout = $file.FullName
    }
})
if ($unreadable) { Write-Warning "Skipped $unreadable files with unreadable or unrecognized rollout metadata." }

if (-not $SessionId) {
    Write-Host "Codex session directory: $sessionsRoot"
    if (-not $candidates) { Write-Host 'No rollout metadata matched this checkout.' }
    $candidates | Sort-Object StartedAt
    return
}

$selected = foreach ($id in ($SessionId | Select-Object -Unique)) {
    $matching = @($candidates | Where-Object SessionId -eq $id)
    if ($matching.Count -ne 1) { throw "Expected one rollout for this checkout and ID $id. Found $($matching.Count)." }
    $matching[0]
}

$stagingRoot = $repoRoot
foreach ($directory in 'agent-trace', 'codex') {
    $stagingRoot = Join-Path $stagingRoot $directory
    $stageItem = Get-Item -LiteralPath $stagingRoot -Force -ErrorAction SilentlyContinue
    if (-not $stageItem) {
        $stageItem = [IO.Directory]::CreateDirectory($stagingRoot)
    }
    if ($stageItem -isnot [IO.DirectoryInfo] -or ($stageItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Expected a regular staging directory: $stagingRoot"
    }
}

foreach ($candidate in $selected) {
    $destination = Join-Path $stagingRoot ([IO.Path]::GetFileName($candidate.Rollout))
    $existing = Get-Item -LiteralPath $destination -Force -ErrorAction SilentlyContinue
    if ($existing) {
        if ($existing.PSIsContainer -or ($existing.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Expected a regular staged file: $destination"
        }
        Write-Host "Preserved existing staged copy: $destination"
        continue
    }
    $temporary = Join-Path $stagingRoot ('.export-' + [Guid]::NewGuid().ToString('N') + '.tmp')
    try {
        $sourceStream = [IO.File]::Open($candidate.Rollout, 'Open', 'Read', 'Read')
        try {
            $destinationStream = [IO.File]::Open($temporary, 'CreateNew', 'Write', 'None')
            try { $sourceStream.CopyTo($destinationStream) } finally { $destinationStream.Dispose() }
        } finally { $sourceStream.Dispose() }
        [IO.File]::Move($temporary, $destination)
        Write-Host "Staged for manual review: $destination"
    } finally {
        [IO.File]::Delete($temporary)
    }
}
