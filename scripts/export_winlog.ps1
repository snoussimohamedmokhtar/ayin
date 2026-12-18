<#
.SYNOPSIS
    Export Windows System and Application log events for Ayin (JSON Lines).

.DESCRIPTION
    Reads the System and Application logs for a date range with Get-WinEvent
    and writes ONLY allow-listed fields, one record per line:

        time, log, record_id, provider, event_id, level, app

    'app' is filled only for application crash/hang events: the executable's
    file name, never its path. No usernames, computer names, user ids or
    message bodies are exported. With -IncludeMessage, a short message is
    added: first line only, at most 160 characters, with the user name,
    computer name, domain, profile path, SIDs, e-mail, IP and MAC addresses
    replaced by placeholders. Ayin cleans it again on import.

    Run it yourself; Ayin never runs it. Reading System and Application does
    not need administrator rights.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\export_winlog.ps1
    powershell -ExecutionPolicy Bypass -File scripts\export_winlog.ps1 -Start 2026-09-01 -End 2026-12-01
#>
[CmdletBinding()]
param(
    [datetime]$Start = (Get-Date).Date.AddDays(-90),
    [datetime]$End = (Get-Date),
    # Default: $env:AYIN_DATA_DIR\winlog\winlog_<start>_<end>.jsonl
    [string]$OutFile,
    [switch]$IncludeMessage
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

$Logs = @('System', 'Application')
$MaxMessageLength = 160
# Providers whose first event property is the application's executable name.
$AppProviders = @{ 'Application Error' = 1000; 'Application Hang' = 1002 }

# The allow-list. Keep in step with ayin/connectors/winlog_json.py.
$Fields = @('time', 'log', 'record_id', 'provider', 'event_id', 'level', 'app')
if ($IncludeMessage) { $Fields += 'message' }

function Get-ScrubbedMessage([System.Diagnostics.Eventing.Reader.EventRecord]$Record) {
    $text = $Record.Message
    if ([string]::IsNullOrWhiteSpace($text)) { return $null }
    $text = ($text -split "`r?`n")[0].Trim()
    foreach ($pair in @(
            @($env:USERPROFILE, '<profile>'),
            @($env:USERNAME, '<user>'),
            @($env:COMPUTERNAME, '<host>'),
            @($env:USERDOMAIN, '<domain>'))) {
        if ($pair[0]) { $text = $text -replace [regex]::Escape($pair[0]), $pair[1] }
    }
    $text = $text -replace '[A-Za-z]:\\Users\\[^\\\s]+', 'C:\Users\<user>'
    $text = $text -replace 'S-1-\d+(-\d+)+', '<sid>'
    $text = $text -replace '[\w.+-]+@[\w-]+(\.[\w-]+)+', '<email>'
    $text = $text -replace '\b\d{1,3}(\.\d{1,3}){3}\b', '<ip>'
    $text = $text -replace '\b([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b', '<mac>'
    $text = $text -replace '\b([0-9A-Fa-f]{1,4}:){2,7}[0-9A-Fa-f]{1,4}\b', '<ip>'
    if ($text.Length -gt $MaxMessageLength) { $text = $text.Substring(0, $MaxMessageLength) }
    return $text
}

function Test-InsideRepo([string]$Path) {
    $repo = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..')).TrimEnd('\') + '\'
    $full = [System.IO.Path]::GetFullPath($Path)
    return $full.StartsWith($repo, [System.StringComparison]::OrdinalIgnoreCase)
}

if ($End -le $Start) { throw "-End must be after -Start." }

if (-not $OutFile) {
    if (-not $env:AYIN_DATA_DIR) {
        throw "Set AYIN_DATA_DIR (a folder outside the repo) or pass -OutFile."
    }
    $folder = Join-Path $env:AYIN_DATA_DIR 'winlog'
    New-Item -ItemType Directory -Force -Path $folder | Out-Null
    $OutFile = Join-Path $folder ('winlog_{0:yyyy-MM-dd}_{1:yyyy-MM-dd}.jsonl' -f $Start, $End)
}
$OutFile = [System.IO.Path]::GetFullPath($OutFile)
if (Test-InsideRepo $OutFile) {
    throw "Refusing to write real log data inside the source repo: $OutFile"
}

$header = [ordered]@{
    format  = 'ayin-winlog'
    version = 1
    start   = $Start.ToString("yyyy-MM-dd'T'HH:mm:sszzz")
    end     = $End.ToString("yyyy-MM-dd'T'HH:mm:sszzz")
    fields  = $Fields
}
$lines = New-Object System.Collections.Generic.List[string]
$lines.Add(($header | ConvertTo-Json -Compress))

foreach ($log in $Logs) {
    # FilterHashtable filters inside the event log service: fast on large logs.
    $filter = @{ LogName = $log; StartTime = $Start; EndTime = $End }
    try {
        $events = @(Get-WinEvent -FilterHashtable $filter)
    } catch {
        if ($_.FullyQualifiedErrorId -like 'NoMatchingEventsFound*') { $events = @() } else { throw }
    }
    $count = 0
    foreach ($entry in ($events | Sort-Object -Property RecordId)) {
        $app = $null
        if ($AppProviders.ContainsKey($entry.ProviderName) -and
            $AppProviders[$entry.ProviderName] -eq $entry.Id -and
            $entry.Properties.Count -gt 0 -and $entry.Properties[0].Value) {
            $app = [System.IO.Path]::GetFileName([string]$entry.Properties[0].Value).ToLowerInvariant()
        }
        $record = [ordered]@{
            time      = $entry.TimeCreated.ToString("yyyy-MM-dd'T'HH:mm:sszzz")
            log       = $log
            record_id = [long]$entry.RecordId
            provider  = $entry.ProviderName
            event_id  = [int]$entry.Id
            level     = [int]$entry.Level
            app       = $app
        }
        if ($IncludeMessage) { $record['message'] = Get-ScrubbedMessage $entry }
        $lines.Add(($record | ConvertTo-Json -Compress))
        $count++
    }
    Write-Host ("{0}: {1} events" -f $log, $count)
}

$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllLines($OutFile, $lines, $utf8NoBom)
Write-Host "Wrote $OutFile"
Write-Host "Import it with: ayin winlog import `"$OutFile`""
