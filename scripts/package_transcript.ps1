#Requires -Version 5.1
<#
.SYNOPSIS
Creates and verifies agent-trace.zip and chat_transcript.zip at the checkout root.
.DESCRIPTION
Before using -Reviewed, manually open log.txt and every staged rollout. Confirm that
the rollouts are complete and specific to this challenge. Remove credentials,
private data, and unrelated history from the copies. Record redactions or missing
exports in log.txt without including the sensitive details. Re-review any changed
files before running the script again.

This script packages the Codex staging layout for this checkout. Only regular
rollout JSONL files in agent-trace/codex are accepted. The outer ZIP contains only
log.txt and agent-trace.zip at its root. Both ZIPs are verified before publication.
.EXAMPLE
.\scripts\package_transcript.ps1 -Reviewed
#>
[CmdletBinding()]
param([switch] $Reviewed)

$ErrorActionPreference = 'Stop'
if (-not $Reviewed) {
    throw 'Manually review log.txt and every staged rollout for credentials, private data, and unrelated history before using -Reviewed.'
}

Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem

function New-VerifiedZip {
    param([string] $Path, [System.Collections.IDictionary] $Members)

    $hashes = @{}
    $zip = [IO.Compression.ZipFile]::Open($Path, 'Create')
    try {
        foreach ($member in $Members.GetEnumerator()) {
            $hashes[$member.Key] = (Get-FileHash -LiteralPath $member.Value -Algorithm SHA256).Hash
            [void] [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $member.Value, $member.Key)
        }
    } finally { $zip.Dispose() }

    $zip = [IO.Compression.ZipFile]::OpenRead($Path)
    try {
        if ($zip.Entries.Count -ne $Members.Count) { throw "Unexpected ZIP entry count: $Path" }
        foreach ($name in $Members.Keys) {
            $entry = $zip.GetEntry($name)
            if (-not $entry) { throw "Missing ZIP member: $name" }
            $stream = $entry.Open()
            try { $hash = (Get-FileHash -InputStream $stream -Algorithm SHA256).Hash } finally { $stream.Dispose() }
            if ($hash -ne $hashes[$name]) { throw "ZIP member failed SHA-256 verification: $name" }
        }
    } finally { $zip.Dispose() }
}

$repoRoot = (Get-Item -LiteralPath (Split-Path -Parent $PSScriptRoot)).FullName
$log = Get-Item -LiteralPath (Join-Path $repoRoot 'log.txt') -Force
if ($log -isnot [IO.FileInfo] -or ($log.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $log.Length -eq 0) {
    throw 'Expected a nonempty, regular log.txt at the checkout root.'
}

$stage = Get-Item -LiteralPath (Join-Path $repoRoot 'agent-trace') -Force
if ($stage -isnot [IO.DirectoryInfo] -or ($stage.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    throw 'Expected a regular agent-trace directory at the checkout root.'
}
$toolDirectories = @(Get-ChildItem -LiteralPath $stage.FullName -Force)
if ($toolDirectories.Count -ne 1 -or $toolDirectories[0].Name -cne 'codex' -or
    $toolDirectories[0] -isnot [IO.DirectoryInfo] -or ($toolDirectories[0].Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    throw 'Expected agent-trace to contain only the regular codex directory.'
}
$traces = @(Get-ChildItem -LiteralPath $toolDirectories[0].FullName -Force | Sort-Object Name)
if (-not $traces) { throw 'Stage and review at least one completed Codex rollout before packaging.' }

$traceMembers = [ordered]@{}
foreach ($trace in $traces) {
    if ($trace -isnot [IO.FileInfo] -or ($trace.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        $trace.Length -eq 0 -or $trace.Name -cnotmatch '^rollout-[0-9T-]+-([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})\.jsonl$') {
        throw "Unexpected item in agent-trace/codex: $($trace.Name)"
    }
    if ($Matches[1] -in @($env:CODEX_THREAD_ID, $env:CODEX_SESSION_ID)) {
        throw "Found the calling Codex session in staging. Close it and stage its completed rollout: $($trace.Name)"
    }
    $traceMembers.Add("agent-trace/codex/$($trace.Name)", $trace.FullName)
}

$archiveNames = 'agent-trace.zip', 'chat_transcript.zip'
foreach ($name in $archiveNames) {
    $existing = Get-Item -LiteralPath (Join-Path $repoRoot $name) -Force -ErrorAction SilentlyContinue
    if ($existing -and ($existing -isnot [IO.FileInfo] -or ($existing.Attributes -band [IO.FileAttributes]::ReparsePoint))) {
        throw "Expected a regular archive destination: $name"
    }
}

$scratch = Join-Path $repoRoot ('.transcript-package-' + [Guid]::NewGuid().ToString('N'))
[void] [IO.Directory]::CreateDirectory($scratch)
$traceZip = Join-Path $scratch 'agent-trace.zip'
$transcriptZip = Join-Path $scratch 'chat_transcript.zip'
try {
    New-VerifiedZip -Path $traceZip -Members $traceMembers
    New-VerifiedZip -Path $transcriptZip -Members ([ordered]@{'log.txt' = $log.FullName; 'agent-trace.zip' = $traceZip})

    foreach ($name in $archiveNames) {
        Move-Item -LiteralPath (Join-Path $scratch $name) -Destination (Join-Path $repoRoot $name) -Force
    }
    Write-Host 'Verified agent-trace.zip members:'
    $traceMembers.Keys | Write-Host
    Write-Host 'Verified chat_transcript.zip root entries: log.txt, agent-trace.zip'
} finally {
    [IO.File]::Delete($traceZip)
    [IO.File]::Delete($transcriptZip)
    [IO.Directory]::Delete($scratch)
}
