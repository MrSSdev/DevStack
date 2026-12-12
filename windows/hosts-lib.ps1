# Pure Windows hosts-file transformation. No privileges or WSL calls here.
Set-StrictMode -Version Latest
$DevStackBegin = '# BEGIN DevStack managed domains'
$DevStackEnd = '# END DevStack managed domains'
$DevStackLegacy = '# DevStack local domains'
function Test-DevStackLocalPanelDomain([string]$Domain) {
    $ordinal = [System.StringComparison]::Ordinal
    return ([string]::Equals($Domain, 'devstack.local', $ordinal) -or
        [string]::Equals($Domain, 'paperclip.local', $ordinal))
}

function Test-DevStackHostsDomain([string]$Domain) {
    return ($Domain -cmatch '^[a-z][a-z0-9-]{0,39}\.test\z' -or
        (Test-DevStackLocalPanelDomain $Domain))
}

function Test-DevStackManualHostMapping([string]$Line, [string]$Domain) {
    # Ignore comments and recognize the target in any hostname field, including
    # a custom IPv6 mapping. Do not copy the address into the managed block.
    $fields = @(($Line -split '#', 2)[0].Trim([char[]]@(' ', [char]9)) -split '[ \t]+')
    if ($fields.Count -lt 2) { return $false }
    $address = $null
    if (-not [System.Net.IPAddress]::TryParse($fields[0], [ref]$address)) { return $false }
    foreach ($alias in $fields[1..($fields.Count - 1)]) {
        if ($alias -cmatch '\A[A-Za-z0-9.-]+\z' -and
            [string]::Equals($alias, $Domain, [System.StringComparison]::OrdinalIgnoreCase)) {
            return $true
        }
    }
    return $false
}

function Get-DevStackManagedHostsContent {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory=$true)][string]$Original,
        [Parameter(Mandatory=$true)][string[]]$Domains
    )

    # Do not let the current PowerShell culture choose which exact names are written.
    $valid = [System.Collections.Generic.SortedSet[string]]::new([System.StringComparer]::Ordinal)
    foreach ($domain in $Domains) {
        if (-not (Test-DevStackHostsDomain $domain)) {
            throw "Invalid DevStack domain: $domain"
        }
        [void]$valid.Add($domain)
    }
    if (-not $valid.Contains('devstack.local')) {
        throw 'Missing verified devstack.local; existing Windows hosts left unchanged.'
    }
    # Accept earlier managed-file contents for replacement, but never export
    # the reserved private Runner name to Windows again. A genuine registered
    # project .test name remains untouched, even if it is named paperclip.test.
    [void]$valid.Remove('devstack.test')

    $remaining = New-Object 'System.Collections.Generic.List[string]'
    $inManaged = $false
    $inLegacy = $false
    $managedBlocks = 0
    $lines = $Original -split '\r?\n'
    foreach ($line in $lines) {
        if ($inManaged) {
            if ($line.Trim() -eq $DevStackEnd) {
                $inManaged = $false
            } else {
                if ($line.Trim() -eq $DevStackBegin) { throw 'Nested DevStack hosts block.' }
                # Strictly guard the managed region against unrelated entries.
                if ($line.Trim()) {
                    $entry = [regex]::Match($line, '^127\.0\.0\.1 ([^ \t]+)\z')
                    if (-not $entry.Success -or -not (Test-DevStackHostsDomain $entry.Groups[1].Value)) {
                        throw 'Unexpected content in the managed DevStack hosts block.'
                    }
                }
            }
            continue
        }
        if ($line.Trim() -eq $DevStackBegin) {
            $inManaged = $true
            $managedBlocks++
            if ($managedBlocks -gt 1) { throw 'Multiple DevStack hosts blocks found.' }
            continue
        }
        if ($line.Trim() -eq $DevStackEnd) { throw 'Unmatched DevStack hosts end marker.' }
        if ($line.Trim() -eq $DevStackLegacy) {
            $inLegacy = $true
            continue
        }
        if ($inLegacy) {
            if ($line -cmatch '^127\.0\.0\.1 [a-z][a-z0-9-]{0,39}\.test$') {
                continue
            }
            if (-not $line.Trim()) {
                # Stop at the blank line after the legacy entries.
                $inLegacy = $false
                continue
            }
            $inLegacy = $false
        }
        [void]$remaining.Add($line)
    }
    if ($inManaged) { throw 'Unterminated DevStack hosts block.' }

    # Manual mappings of the two panel names take precedence. Existing project
    # handling is unchanged; only the managed block may be replaced.
    $valid = @($valid | Where-Object {
        $domain = $_
        if (-not (Test-DevStackLocalPanelDomain $domain)) { return $true }
        foreach ($line in $remaining) {
            if (Test-DevStackManualHostMapping $line $domain) { return $false }
        }
        return $true
    })
    $base = ($remaining -join "`r`n").TrimEnd("`r", "`n")
    $managed = @($DevStackBegin) + @($valid | ForEach-Object { "127.0.0.1 $_" }) + @($DevStackEnd)
    if ($base.Length -eq 0) { return ($managed -join "`r`n") + "`r`n" }
    return $base + "`r`n`r`n" + ($managed -join "`r`n") + "`r`n"
}
