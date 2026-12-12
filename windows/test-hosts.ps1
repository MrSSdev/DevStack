# Pure, unprivileged tests for the Windows hosts migration. Safe in CI.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'hosts-lib.ps1')

function Assert([bool]$valid, [string]$message) {
    if (-not $valid) { throw "Test failed: $message" }
}

$original = "127.0.0.1 localhost`r`n10.12.0.1 internal.example`r`n# hand-written comment`r`n"
$one = Get-DevStackManagedHostsContent -Original $original -Domains @('devstack.local','alpha.test')
Assert ($one.Contains('127.0.0.1 localhost')) 'unrelated loopback retained'
Assert ($one.Contains('10.12.0.1 internal.example')) 'unrelated mapping retained'
Assert ($one.Contains('# hand-written comment')) 'unrelated comment retained'
Assert ($one.Contains('127.0.0.1 alpha.test')) 'project added'
Assert ($one.Contains('# BEGIN DevStack managed domains')) 'managed block created'
Assert (($one -split '127.0.0.1 alpha.test').Count -eq 2) 'no duplicate managed domain'

$again = Get-DevStackManagedHostsContent -Original $one -Domains @('alpha.test','devstack.local')
Assert ($one -ceq $again) 'sync is idempotent'

$changed = Get-DevStackManagedHostsContent -Original $one -Domains @('devstack.local','beta.test')
Assert (-not $changed.Contains('127.0.0.1 alpha.test')) 'removed domain cleaned'
Assert ($changed.Contains('127.0.0.1 beta.test')) 'new domain added'
Assert ($changed.Contains('10.12.0.1 internal.example')) 'unmanaged content intact after change'

$legacy = $original + "`r`n# DevStack local domains`r`n127.0.0.1 devstack.test`r`n127.0.0.1 old.test`r`n`r`n# another unrelated note`r`n"
$migrated = Get-DevStackManagedHostsContent -Original $legacy -Domains @('devstack.local','fresh.test')
Assert (-not $migrated.Contains('# DevStack local domains')) 'legacy marker removed'
Assert (-not $migrated.Contains('127.0.0.1 old.test')) 'legacy stale domain removed'
Assert (-not $migrated.Contains('127.0.0.1 devstack.test')) 'legacy panel row removed'
Assert ($migrated.Contains('# another unrelated note')) 'legacy trailing custom text retained'

try {
    Get-DevStackManagedHostsContent -Original $original -Domains @('devstack.local','a.example.com') | Out-Null
    throw 'Invalid domain accepted'
} catch {
    Assert ($_.Exception.Message -match 'Invalid DevStack domain') 'invalid domain rejected'
}

try {
    $corrupt = "# BEGIN DevStack managed domains`r`n127.0.0.1 devstack.test`r`n# unrelated`r`n# END DevStack managed domains"
    Get-DevStackManagedHostsContent -Original $corrupt -Domains @('devstack.local') | Out-Null
    throw 'Unexpected managed content accepted'
} catch {
    Assert ($_.Exception.Message -match 'Unexpected content') 'corruption fails closed'
}

# The current exact panel names are accepted together; project names stay .test.
$panels = Get-DevStackManagedHostsContent -Original $one -Domains @('devstack.local','paperclip.local','alpha.test')
Assert ($panels.Contains('127.0.0.1 devstack.local')) 'new DevStack panel is loopback-only'
Assert ($panels.Contains('127.0.0.1 paperclip.local')) 'new Paperclip panel is loopback-only'
Assert ($panels.Contains('127.0.0.1 alpha.test')) 'existing project .test remains present'
Assert (-not $panels.Contains('127.0.0.1 devstack.test')) 'old panel absent from canonical block'
$panelsAgain = Get-DevStackManagedHostsContent -Original $panels -Domains @('alpha.test','paperclip.local','devstack.local','paperclip.local')
Assert ($panels -ceq $panelsAgain) 'new panel transformation is idempotent and deduplicated'
try {
    Get-DevStackManagedHostsContent -Original $panels -Domains @('devstack.test','alpha.test') | Out-Null
    throw 'Legacy browser fallback accepted'
} catch { Assert ($_.Exception.Message -match 'Missing verified devstack.local') 'older inventory does not roll back browser names' }
$privateNotExported = Get-DevStackManagedHostsContent -Original $panels -Domains @('devstack.local','devstack.test','paperclip.test')
Assert (-not $privateNotExported.Contains('127.0.0.1 devstack.test')) 'private Runner name not written to Windows'
Assert ($privateNotExported.Contains('127.0.0.1 paperclip.test')) 'genuine Paperclip-named project preserved'
$withoutPaperclip = Get-DevStackManagedHostsContent -Original $panels -Domains @('devstack.local','alpha.test')
Assert (-not $withoutPaperclip.Contains('paperclip.local')) 'optional unprovisioned Paperclip has no stale alias'
Assert ($withoutPaperclip.Contains('127.0.0.1 devstack.local')) 'DevStack works without Paperclip'

# Preserve manual panel mappings including uppercase aliases not in column two.
$manualLines = @('::1 existing-alias DEVSTACK.LOCAL # handwritten IPv6', '192.0.2.7 PAPERCLIP.LOCAL legacy # handwritten alternate address')
$manual = $original + ($manualLines -join [Environment]::NewLine) + [Environment]::NewLine
$withManual = Get-DevStackManagedHostsContent -Original $manual -Domains @('devstack.local','paperclip.local','alpha.test')
foreach ($line in $manualLines) { Assert ($withManual.Contains($line)) 'manual mapping retained exactly' }
Assert (-not $withManual.Contains('127.0.0.1 devstack.local')) 'manual IPv6 alias not shadowed by managed IPv4'
Assert (-not $withManual.Contains('127.0.0.1 paperclip.local')) 'manual nonloopback alias not shadowed'
Assert ($withManual.Contains('127.0.0.1 alpha.test')) 'manual aliases do not change managed projects'
$justComment = $original + '127.0.0.1 handwritten.test # paperclip.local' + [Environment]::NewLine
$withComment = Get-DevStackManagedHostsContent -Original $justComment -Domains @('devstack.local','paperclip.local')
Assert ($withComment.Contains('127.0.0.1 paperclip.local')) 'alias in a comment cannot block managed entry'
$migratedManual = Get-DevStackManagedHostsContent -Original $legacy -Domains @('devstack.local','paperclip.local','alpha.test')
Assert (-not $migratedManual.Contains('127.0.0.1 old.test')) 'historic legacy .test section still migrates'
Assert ($migratedManual.Contains('# another unrelated note')) 'legacy surrounding content retained'

$nonAscii = 'paperclip.local' + [char]0x00E9
$control = 'paperclip.local' + [char]0x001F
$manualInvalid = $original + '::1 ' + $nonAscii + [Environment]::NewLine + '::1 ' + $control + [Environment]::NewLine
$withInvalidManual = Get-DevStackManagedHostsContent -Original $manualInvalid -Domains @('devstack.local','paperclip.local')
Assert ($withInvalidManual.Contains($nonAscii)) 'unmanaged non-ASCII text is preserved'
Assert ($withInvalidManual.Contains($control)) 'unmanaged control character is preserved'
Assert ($withInvalidManual.Contains('127.0.0.1 paperclip.local')) 'only a valid ASCII alias can suppress the managed alias'

foreach ($domain in @('other.local','*.local','devstack.local.example','DEVSTACK.LOCAL','192.0.2.7 paperclip.local',
                      ('paperclip.local' + [char]10),$nonAscii,$control)) {
    try {
        Get-DevStackManagedHostsContent -Original $original -Domains @('devstack.local',$domain) | Out-Null
        throw 'Invalid domain accepted'
    } catch { Assert ($_.Exception.Message -match 'Invalid DevStack domain') 'only exact local names accepted' }
}

try {
    Get-DevStackManagedHostsContent -Original $original -Domains @('devstack.test','paperclip.local') | Out-Null
    throw 'Partial new panel inventory accepted'
} catch { Assert ($_.Exception.Message -match 'Missing verified devstack.local') 'mixed rollout cannot add only Paperclip' }

foreach ($entry in @('192.0.2.7 devstack.local','127.0.0.1 other.local','::1 paperclip.local','127.0.0.1 devstack.local other.test')) {
    $notOwned = (@('# BEGIN DevStack managed domains',$entry,'# END DevStack managed domains') -join [Environment]::NewLine)
    try {
        Get-DevStackManagedHostsContent -Original $notOwned -Domains @('devstack.local') | Out-Null
        throw 'Unexpected managed content accepted'
    } catch { Assert ($_.Exception.Message -match 'Unexpected content') 'managed region accepts only exact owned IPv4 entries' }
}

Write-Host 'Windows DevStack hosts sync tests: OK'
