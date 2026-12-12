$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
[xml]$doc = Get-Content -LiteralPath (Join-Path $root 'Package.appxmanifest') -Raw
$defs = @($doc.SelectNodes("//*[local-name()='Definition']"))
$ids = @($defs | ForEach-Object { $_.GetAttribute('Id') })
if ($ids.Count -ne 2 -or $ids -notcontains 'DevStack_WSL' -or $ids -notcontains 'DevStack_Services') { throw 'Need the two original definition IDs' }
foreach ($def in $defs) {
    $caps = @($def.SelectNodes("./*[local-name()='Capabilities']/*[local-name()='Capability']"))
    if ($caps.Count -ne 1) { throw 'Each widget must have exactly one capability' }
    $sizes = @($caps[0].SelectNodes("./*[local-name()='Size']"))
    if ($sizes.Count -ne 1 -or $sizes[0].GetAttribute('Name') -ne 'large') { throw 'Capability must contain exactly one Size=large' }
}
$clsid = $doc.SelectSingleNode("//*[local-name()='Class']").GetAttribute('Id')
$activation = $doc.SelectSingleNode("//*[local-name()='CreateInstance']").GetAttribute('ClassId')
if ($clsid -ne $activation -or $clsid -ne '6DE550FB-ECB8-4955-87E2-4943E247E34A') { throw 'CLSID mismatch' }
$previousVersion = [version]'0.5.4.0'
$successorVersion = [version]'0.5.5.0'
if ($doc.Package.Identity.Name -cne 'MrSSdev.DevStack.Widgets' -or
    $doc.Package.Identity.Publisher -cne 'CN=DevStack Widgets Development' -or
    [string]$doc.Package.Identity.Version -cne $successorVersion.ToString() -or
    $successorVersion -le $previousVersion) { throw 'Expected the same widget identity and its exact newer package version' }
foreach ($icon in @('WSL','DevStack','Nginx','PHP','MariaDB','Redis')) {
    if (-not (Test-Path (Join-Path $root "ProviderAssets/UI_$icon.png"))) { throw "Missing UI glyph $icon" }
}
foreach ($name in @('WSL', 'DevStack')) {
    $card = Get-Content -LiteralPath (Join-Path $root "Templates/$name.json") -Raw | ConvertFrom-Json
    if ($card.type -ne 'AdaptiveCard' -or $card.version -ne '1.5') { throw "Invalid legacy template $name" }
}
Write-Host 'PASS: two definitions, one large size per Capability, original COM identity, six glyphs'

# Verify the real installer is syntactically valid and keeps both reset points.
# Execute only its deployment tail with mocked commands: never deploy/stop
# real processes on the CI runner.
$installer = Join-Path $PSScriptRoot 'Install-Widgets.ps1'
$tokens = $null
$parseErrors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($installer, [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count -gt 0) { throw 'Widget installer syntax failed' }
# Exercise the exact side-effect-free identity guard in each real installer.
# The built and signed bundle is also checked by Migrate -VerifyOnly later in CI.
$migration = Join-Path $PSScriptRoot 'Migrate-DevStackWindows.ps1'
$migrationAst = [System.Management.Automation.Language.Parser]::ParseFile($migration, [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count -gt 0) { throw 'Widget migration syntax failed' }
foreach ($scriptAst in @($ast,$migrationAst)) {
    $guard = @($scriptAst.FindAll({
        param($node)
        $node -is [Management.Automation.Language.IfStatementAst] -and
            $node.Clauses[0].Item1.Extent.Text.Contains('$manifest.Package.Identity.Name') -and
            $node.Clauses[0].Item1.Extent.Text.Contains('$manifest.Package.Identity.Version')
    }, $true))
    if ($guard.Count -ne 1) { throw 'Expected an exact MSIX identity/version guard' }
    $requireIdentity = [scriptblock]::Create($guard[0].Extent.Text)
    foreach ($case in @('previous','successor','newer','wrong-name','wrong-publisher')) {
        [xml]$manifest = $doc.OuterXml
        switch ($case) {
            'previous' { $manifest.Package.Identity.SetAttribute('Version', $previousVersion.ToString()) }
            'newer' { $manifest.Package.Identity.SetAttribute('Version', '0.5.6.0') }
            'wrong-name' { $manifest.Package.Identity.SetAttribute('Name', 'Example.Fixture') }
            'wrong-publisher' { $manifest.Package.Identity.SetAttribute('Publisher', 'CN=Fixture') }
        }
        $failed = $false
        try { & $requireIdentity } catch { $failed = $true }
        if ($failed -ne ($case -ne 'successor')) { throw "Bad package identity guard result: $($scriptAst.Extent.File) / $case" }
    }
}
Write-Host "PASS: accepted package identity at $successorVersion; both installers refuse previous, newer, or unrelated package bytes"

$commands = @($ast.FindAll({
    param($node)
    $node -is [System.Management.Automation.Language.CommandAst]
}, $true))
$deploy = @($commands | Where-Object { $_.GetCommandName() -eq 'Add-AppxPackage' })
$resets = @($commands | Where-Object { $_.GetCommandName() -eq 'Stop-Process' })
if ($deploy.Count -ne 1 -or $resets.Count -ne 2 -or
    $resets[0].Extent.StartOffset -ge $deploy[0].Extent.StartOffset -or
    $resets[1].Extent.StartOffset -le $deploy[0].Extent.EndOffset) {
    throw 'Expected a reset before deployment and another after deployment'
}
$tail = [scriptblock]::Create((Get-Content -LiteralPath $installer -Raw).Substring($deploy[0].Extent.StartOffset))
foreach ($scenario in @('ok','deferred','deployment-error','previous-version','wrong-version','bad-status','missing-package')) {
    & {
        $calls = [System.Collections.Generic.List[string]]::new()
        $msix = 'mock.msix'
        $manifest = $doc
        $DeferFirstOpenReset = $scenario -eq 'deferred'
        $complete = { $calls.Add('first-open') }
        function Add-AppxPackage {
            [CmdletBinding()]
            param([string]$Path)
            $calls.Add('deploy')
            if ($scenario -eq 'deployment-error') { throw 'Mock deployment failure' }
        }
        function Get-AppxPackage {
            [CmdletBinding()]
            param([string]$Name)
            $calls.Add('verify')
            if ($scenario -eq 'missing-package') { return }
            $version = switch ($scenario) {
                'previous-version' { $previousVersion.ToString() }
                'wrong-version' { '0.5.6.0' }
                default { [string]$doc.Package.Identity.Version }
            }
            $status = if ($scenario -eq 'bad-status') { 'Error' } else { 'Ok' }
            [pscustomobject]@{ Name=$Name; Version=$version; Status=$status }
        }
        function Get-Process {
            [CmdletBinding()]
            param([string[]]$Name)
            if (($Name -join ',') -ne 'WidgetBoard,DevStack.Widgets') { throw 'Unexpected reset target' }
            $calls.Add('get-process')
            [pscustomobject]@{ Name='WidgetBoard' }
        }
        function Stop-Process {
            [CmdletBinding()]
            param([Parameter(ValueFromPipeline=$true)]$InputObject, [switch]$Force)
            process {
                if (!$Force) { throw 'Expected forced widget process reset' }
                $calls.Add('reset')
            }
        }
        $failed = $false
        try { & $tail | Out-Null } catch { $failed = $true }
        $expected = switch ($scenario) {
            'ok' { 'deploy,verify,get-process,reset,first-open' }
            'deferred' { 'deploy,verify,get-process,reset' }
            'deployment-error' { 'deploy' }
            default { 'deploy,verify' }
        }
        if (($calls -join ',') -ne $expected -or $failed -ne ($scenario -notin @('ok','deferred'))) {
            throw "Installer post-update reset test failed: $scenario ($($calls -join ','))"
        }
    }
}
Write-Host 'PASS: post-update reset after verified installation only (mocked commands)'

# Execute the actual finalizer with mocked package, user input and process
# commands. Assert the first-open confirmation precedes the scoped reset.
$finalizer = Join-Path $PSScriptRoot 'Complete-WidgetUpdate.ps1'
$tokens = $null
$parseErrors = $null
$finalizerAst = [System.Management.Automation.Language.Parser]::ParseFile($finalizer, [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count -gt 0) { throw 'First-open finalizer syntax failed' }
$forbidden = @($finalizerAst.FindAll({
    param($node)
    $node -is [System.Management.Automation.Language.CommandAst] -and
        $node.GetCommandName() -in @('wsl','wsl.exe','Start-Job','Register-ScheduledTask','schtasks','schtasks.exe','Start-Process','Start-Sleep')
}, $true))
if ($forbidden.Count) { throw 'First-open reset must not start WSL, a watcher, a task, or a guessed delay.' }
foreach ($scenario in @('confirmed','skip','no-process','wrong-session','missing-package','bad-status','reset-error')) {
    & {
        $calls = [System.Collections.Generic.List[string]]::new()
        function Get-AppxPackage {
            [CmdletBinding()]
            param([string]$Name)
            if ($Name -ne 'MrSSdev.DevStack.Widgets') { throw 'Wrong package' }
            $calls.Add('verify')
            if ($scenario -eq 'missing-package') { return }
            $status = if ($scenario -eq 'bad-status') { 'Error' } else { 'Ok' }
            [pscustomobject]@{ Name=$Name; Status=$status }
        }
        function Read-Host {
            param([string]$Prompt)
            $calls.Add('first-open-confirmed')
            if ($scenario -eq 'skip') { return 'SKIP' }
            return ''
        }
        function Get-Process {
            [CmdletBinding()]
            param([int]$Id,[string[]]$Name)
            if ($PSBoundParameters.ContainsKey('Id')) {
                if ($Id -ne $PID) { throw 'Must read current session' }
                $calls.Add('session')
                return [pscustomobject]@{SessionId=7}
            }
            if (($Name -join ',') -ne 'WidgetBoard,DevStack.Widgets') { throw 'Unexpected process targets' }
            $calls.Add('get-process')
            if ($scenario -eq 'no-process') { return }
            [pscustomobject]@{Name='WidgetBoard';SessionId=8}
            if ($scenario -eq 'wrong-session') { return }
            [pscustomobject]@{Name='WidgetBoard';SessionId=7}
            [pscustomobject]@{Name='DevStack.Widgets';SessionId=7}
        }
        function Stop-Process {
            [CmdletBinding()]
            param([Parameter(ValueFromPipeline=$true)]$InputObject,[switch]$Force)
            process {
                if (!$Force -or $InputObject.SessionId -ne 7) { throw 'Wrong session or missing force' }
                $calls.Add('reset-'+$InputObject.Name)
                if ($scenario -eq 'reset-error') { Write-Error 'Mock process reset failure' }
            }
        }
        $failed = $false
        try { & $finalizer | Out-Null } catch { $failed = $true }
        $expected = switch ($scenario) {
            'confirmed' {'verify,first-open-confirmed,session,get-process,reset-WidgetBoard,reset-DevStack.Widgets'}
            'reset-error' {'verify,first-open-confirmed,session,get-process,reset-WidgetBoard,reset-DevStack.Widgets'}
            'skip' {'verify,first-open-confirmed'}
            'no-process' {'verify,first-open-confirmed,session,get-process'}
            'wrong-session' {'verify,first-open-confirmed,session,get-process'}
            default {'verify'}
        }
        if (($calls -join ',') -ne $expected -or $failed -ne ($scenario -in @('missing-package','bad-status','reset-error'))) {
            throw "First-open reset test failed: $scenario ($($calls -join ',')); failure=$failed"
        }
    }
}
Write-Host 'PASS: one-time reset after first-open confirmation, optional integration order, deferral, session isolation and failure handling (mocked commands)'
