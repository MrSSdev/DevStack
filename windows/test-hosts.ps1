# Pure, unprivileged tests for the Windows hosts migration. Safe in CI.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'hosts-lib.ps1')

function Assert([bool]$valid, [string]$message) {
    if (-not $valid) { throw "Test failed: $message" }
}

$original = "127.0.0.1 localhost`r`n10.12.0.1 internal.example`r`n# hand-written comment`r`n"
$one = Get-DevStackManagedHostsContent -Original $original -Domains @('devstack.test','alpha.test')
Assert ($one.Contains('127.0.0.1 localhost')) 'unrelated loopback retained'
Assert ($one.Contains('10.12.0.1 internal.example')) 'unrelated mapping retained'
Assert ($one.Contains('# hand-written comment')) 'unrelated comment retained'
Assert ($one.Contains('127.0.0.1 alpha.test')) 'project added'
Assert ($one.Contains('# BEGIN DevStack managed domains')) 'managed block created'
Assert (($one -split '127.0.0.1 alpha.test').Count -eq 2) 'no duplicate managed domain'

$again = Get-DevStackManagedHostsContent -Original $one -Domains @('alpha.test','devstack.test')
Assert ($one -ceq $again) 'sync is idempotent'

$changed = Get-DevStackManagedHostsContent -Original $one -Domains @('devstack.test','beta.test')
Assert (-not $changed.Contains('127.0.0.1 alpha.test')) 'removed domain cleaned'
Assert ($changed.Contains('127.0.0.1 beta.test')) 'new domain added'
Assert ($changed.Contains('10.12.0.1 internal.example')) 'unmanaged content intact after change'

$legacy = $original + "`r`n# DevStack local domains`r`n127.0.0.1 devstack.test`r`n127.0.0.1 old.test`r`n`r`n# another unrelated note`r`n"
$migrated = Get-DevStackManagedHostsContent -Original $legacy -Domains @('devstack.test','fresh.test')
Assert (-not $migrated.Contains('# DevStack local domains')) 'legacy marker removed'
Assert (-not $migrated.Contains('127.0.0.1 old.test')) 'legacy stale domain removed'
Assert ($migrated.Contains('# another unrelated note')) 'legacy trailing custom text retained'

try {
    Get-DevStackManagedHostsContent -Original $original -Domains @('devstack.test','a.example.com') | Out-Null
    throw 'Invalid domain accepted'
} catch {
    Assert ($_.Exception.Message -match 'Invalid DevStack domain') 'invalid domain rejected'
}

try {
    $corrupt = "# BEGIN DevStack managed domains`r`n127.0.0.1 devstack.test`r`n# unrelated`r`n# END DevStack managed domains"
    Get-DevStackManagedHostsContent -Original $corrupt -Domains @('devstack.test') | Out-Null
    throw 'Unexpected managed content accepted'
} catch {
    Assert ($_.Exception.Message -match 'Unexpected content') 'corruption fails closed'
}
$projectDomains = @('devstack.test', 'alpha.test')
$tools = @('paperclip.test')
$withTool = Get-DevStackManagedHostsContent -Original $one -Domains $projectDomains -ToolDomains $tools
Assert (($withTool -split '127.0.0.1 paperclip.test').Count -eq 2) 'one fixed loopback alias added'
Assert ($withTool.Contains('127.0.0.1 alpha.test')) 'existing project retained with a tool alias'
$repeatTool = Get-DevStackManagedHostsContent -Original $withTool -Domains $projectDomains -ToolDomains $tools
Assert ($repeatTool -ceq $withTool) 'repeat is idempotent'
$withoutTool = Get-DevStackManagedHostsContent -Original $withTool -Domains $projectDomains -ToolDomains @()
Assert ($withoutTool -ceq $one) 'missing tool state contributes no entry'

foreach ($manual in @(
    "127.0.0.1 Paperclip.TEST",
    "::1 other.test Paperclip.TEST # hand-written IPv6",
    "192.0.2.4 another.test paperclip.test # hand-written conflict"
)) {
    $manualOriginal = $original + $manual + "`r`n"
    $expected = Get-DevStackManagedHostsContent -Original $manualOriginal -Domains $projectDomains
    $actual = Get-DevStackManagedHostsContent -Original $manualOriginal -Domains $projectDomains -ToolDomains $tools
    Assert ($actual -ceq $expected) 'an existing manual alias is a no-op'
}
try {
    Get-DevStackManagedHostsContent -Original $original -Domains $projectDomains -ToolDomains @('*.test') | Out-Null
    throw 'Unsafe tool domain accepted'
} catch {
    Assert ($_.Exception.Message -match 'Invalid DevStack tool domain') 'wildcard tool alias rejected'
}

$panels = @('devstack.local','paperclip.local')
$withPanels = Get-DevStackManagedHostsContent -Original $withTool -Domains $projectDomains -ToolDomains ($tools + $panels)
foreach ($panel in $panels) {
    Assert (($withPanels -split ([Regex]::Escape("127.0.0.1 $panel"))).Count -eq 2) 'panel alias added once'
}
$panelsAgain = Get-DevStackManagedHostsContent -Original $withPanels -Domains $projectDomains -ToolDomains ($tools + $panels)
Assert ($panelsAgain -ceq $withPanels) 'panel aliases can be resynchronized'
$panelsRemoved = Get-DevStackManagedHostsContent -Original $withPanels -Domains $projectDomains -ToolDomains $tools
Assert ($panelsRemoved -ceq $withTool) 'rollback removes only the two new aliases'
$manualLocal = $original + "::1 PAPERCLIP.LOCAL" + [Environment]::NewLine
$manualResult = Get-DevStackManagedHostsContent -Original $manualLocal -Domains $projectDomains -ToolDomains $panels
Assert ($manualResult.Contains('::1 PAPERCLIP.LOCAL') -and -not $manualResult.Contains('127.0.0.1 paperclip.local')) 'manual panel alias wins'
foreach ($invalid in @('other.local','*.local','192.0.2.4 paperclip.local')) {
    try {
        Get-DevStackManagedHostsContent -Original $one -Domains $projectDomains -ToolDomains @($invalid) | Out-Null
        throw 'Invalid local panel alias accepted'
    } catch {
        Assert ($_.Exception.Message -match 'Invalid DevStack tool domain') 'invalid local panel alias rejected'
    }
}

Write-Host 'Windows DevStack hosts sync tests: OK'
