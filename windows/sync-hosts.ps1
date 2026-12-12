# Run as Administrator in Windows PowerShell 5.1+ or PowerShell 7.
# The bootstrap may import only CA trust; the installed task owns hosts.
[CmdletBinding()]
param([switch]$TrustCaOnly)

$ErrorActionPreference = 'Stop'
$admin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { throw 'Run PowerShell as Administrator.' }

if (-not $TrustCaOnly) {
    # Preserve the manual command as a signal to the one preinstalled owner.
    # It no longer imports a CA or writes a second append-only hosts section.
    $taskName = 'DevStack Hosts Event Sync'
    if (-not (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue)) {
        throw 'Install the current DevStack Hosts Event Sync Windows bundle first.'
    }
    Start-ScheduledTask -TaskName $taskName
    exit 0
}

$localCert = Join-Path $env:TEMP 'devstack-rootCA.pem'
# Do not pass a Windows path to wslpath through wsl.exe: PowerShell/WSL can
# strip backslashes during native argument conversion. The exported PEM is
# a public certificate, so safely transfer its ASCII text over stdout.
$certLines = @(& wsl.exe -d Ubuntu-26.04 -u root -- cat /var/lib/devstack/ca/rootCA.pem)
if ($LASTEXITCODE -ne 0) { throw 'Could not read the local CA certificate from WSL.' }
if ($certLines.Count -lt 3 -or
    $certLines[0].Trim() -ne '-----BEGIN CERTIFICATE-----' -or
    $certLines[-1].Trim() -ne '-----END CERTIFICATE-----') {
    throw 'WSL returned an invalid PEM certificate. Nothing was imported into Windows.'
}
[System.IO.File]::WriteAllLines($localCert, [string[]]$certLines, [System.Text.Encoding]::ASCII)
Write-Host 'SHA-256 hash of the public CA PEM file:' -ForegroundColor Cyan
& certutil.exe -hashfile $localCert SHA256
if ($LASTEXITCODE -ne 0) { throw 'Could not verify the exported CA file.' }
$confirm = Read-Host 'Trust this NEW LOCAL root CA for Windows? Type YES'
if ($confirm -ne 'YES') { Write-Warning 'Skipped CA trust. Browser will warn until installed.'; exit 0 }
& certutil.exe -addstore -f Root $localCert
if ($LASTEXITCODE -ne 0) { throw 'Failed to trust local CA.' }
Write-Host 'DevStack Local CA trusted.' -ForegroundColor Green
