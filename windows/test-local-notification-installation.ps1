# Run only on a disposable Windows CI machine, not a workstation.
param([Parameter(Mandatory=$true)][string]$PackageRoot)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true') { throw 'Disposable GitHub runner required.' }

function Assert-Rejected([scriptblock]$Action, [string]$Label) {
    $rejected = $false
    try { & $Action | Out-Null } catch { $rejected = $true }
    if (-not $rejected) { throw "Unexpected success: $Label" }
}
function Assert-True([bool]$Condition, [string]$Label) {
    if (-not $Condition) { throw $Label }
}
# Compare the actual security properties, not NTFS's representation of
# descriptor control flags (e.g. auto-inheritance) in a raw SDDL string.
# Get-Acl after Set-Acl also observes any normalization by Windows.
function Get-AclSignature([System.Security.AccessControl.FileSystemSecurity]$Acl) {
    $sidType = [Security.Principal.SecurityIdentifier]
    $rules = @($Acl.GetAccessRules($true, $true, $sidType) | ForEach-Object {
        '{0}|{1}|{2}|{3}|{4}|{5}' -f $_.IdentityReference.Value,
            [int]$_.FileSystemRights, $_.AccessControlType,
            $_.InheritanceFlags, $_.PropagationFlags, $_.IsInherited
    } | Sort-Object)
    return (@(
        $Acl.GetOwner($sidType).Value
        $Acl.GetGroup($sidType).Value
        [string]$Acl.AreAccessRulesProtected
        [string]$Acl.AreAccessRulesCanonical
    ) + $rules) -join ';'
}
function Assert-UnchangedAcl([string]$Path, [System.Security.AccessControl.FileSystemSecurity]$Before, [string]$Label) {
    $after = Get-Acl -LiteralPath $Path
    if ((Get-AclSignature $Before) -cne (Get-AclSignature $after)) {
        throw "$Label. Before: $($Before.Sddl); after: $($after.Sddl)"
    }
    if ($Before.Sddl -cne $after.Sddl) {
        Write-Output "ACL rules, owner, group and inheritance unchanged; descriptor normalized for $Path. Before: $($Before.Sddl); after: $($after.Sddl)"
    }
}

# Exercise the actual permission-check function without sending notifications
# to an unattended desktop. The real first toast is a workstation test.
$source = Join-Path $PSScriptRoot '..\scripts\windows-local-notification.ps1'
$tokens = $null
$errors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile((Resolve-Path $source), [ref]$tokens, [ref]$errors)
Assert-True ($errors.Count -eq 0) 'Invalid WinRT script'
$definition = $ast.Find({ param($node)
    $node -is [Management.Automation.Language.FunctionDefinitionAst] -and
        $node.Name -eq 'Assert-DevStackNotificationSetting'
}, $true)
Assert-True ($null -ne $definition) 'Missing notification setting check'
. ([scriptblock]::Create($definition.Extent.Text))
Assert-DevStackNotificationSetting { 'Enabled' }
Assert-DevStackNotificationSetting { throw [Runtime.InteropServices.COMException]::new('Not found', -2147023728) }
foreach ($setting in @('DisabledForApplication', 'DisabledForUser', 'DisabledByGroupPolicy', 'DisabledByManifest', $null)) {
    Assert-Rejected { Assert-DevStackNotificationSetting { $setting } } "Blocked setting: $setting"
}
Assert-Rejected { Assert-DevStackNotificationSetting { throw [Runtime.InteropServices.COMException]::new('Access denied', -2147024891) } } 'Unrelated HRESULT'
Write-Output 'First-notification HRESULT and disabled-setting handling: OK.'

# Use the real functions, without changing associations on the runner.
foreach ($name in @('Select-DevStackPanelHost', 'Test-DevStackCanonicalPwa', 'Get-DevStackCanonicalPwaTarget', 'New-DevStackToastXml')) {
    $definition = $ast.Find({ param($node)
        $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name
    }, $true)
    Assert-True ($null -ne $definition) "Missing function: $name"
    . ([scriptblock]::Create($definition.Extent.Text))
}
$crlf = [string][char]13 + [char]10
$begin = '# BEGIN DevStack managed domains' + $crlf
$end = '# END DevStack managed domains' + $crlf
$legacy = $begin + "127.0.0.1 devstack.test$($crlf)127.0.0.1 existing.test$($crlf)" + $end
$canonical = $begin + "127.0.0.1 existing.test$($crlf)127.0.0.1 devstack.local$($crlf)127.0.0.1 paperclip.local$($crlf)" + $end
$panel = Select-DevStackPanelHost $canonical
Assert-True ($panel -ceq 'devstack.local') 'Canonical managed loopback projection, with independent project .test aliases'
Assert-True ($null -eq (Select-DevStackPanelHost $legacy)) 'Legacy-only panel aliases do not enroll this package'
Assert-True ($null -eq (Select-DevStackPanelHost '')) 'Missing enrollment supplies no panel address'
Assert-True ($null -eq (Select-DevStackPanelHost ("::1 DEVSTACK.local. # manual conflict$($crlf)" + $canonical))) 'Unmanaged canonical alias blocks launch'
Assert-True ($null -eq (Select-DevStackPanelHost ($canonical.Replace('127.0.0.1 devstack.local', '192.0.2.1 devstack.local')))) 'Non-loopback managed entry cannot enroll'
Assert-True ($null -eq (Select-DevStackPanelHost ($canonical.Replace("127.0.0.1 devstack.local$($crlf)", '')))) 'Paperclip alone cannot enroll the DevStack panel'
Assert-True ($null -eq (Select-DevStackPanelHost ($canonical + $canonical))) 'Multiple managed blocks are ambiguous'
Assert-True ($null -eq (Select-DevStackPanelHost ($canonical.Replace($end, '')))) 'Interrupted projection cannot enroll'
Assert-True ($null -eq (Select-DevStackPanelHost ($canonical.Replace("127.0.0.1 devstack.local", "127.0.0.1 devstack.local$($crlf)127.0.0.1 devstack.local")))) 'Duplicate panel enrollment rejected'
Write-Output 'Canonical managed panel enrollment: OK.'

function New-PwaFixture([string]$Name, [string]$AppId, [string]$Suffix = '123456789abcd') {
    [pscustomobject]@{
        Name = $Name
        Status = 'Ok'
        PackageFamilyName = "${Name}_$Suffix"
        PackageFullName = $Name
        Manifest = [xml](@"
<Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10"
         xmlns:uap="http://schemas.microsoft.com/appx/manifest/uap/windows10"
         xmlns:uap10="http://schemas.microsoft.com/appx/manifest/uap/windows10/10">
 <Identity Name="$Name"/>
 <Dependencies>
  <uap10:HostRuntimeDependency Name="Microsoft.MicrosoftEdge.Stable" Publisher="CN=Microsoft Corporation, O=Microsoft Corporation, L=Redmond, S=Washington, C=US"/>
 </Dependencies>
 <Applications><Application uap10:HostId="PWA" uap10:Parameters="--app-id=$AppId --other-switch">
  <Extensions><uap:Extension Category="windows.protocol"><uap:Protocol Name="web+devstack"/></uap:Extension></Extensions>
 </Application></Applications>
</Package>
"@)
    }
}
$localPwa = New-PwaFixture 'devstack.local-0123ABCD' 'onaepklmjokdbcpklnlobddmigncphki'
$legacyPwa = New-PwaFixture 'devstack.test-0123ABCD' 'knlgfgpioblkmdmmnajdhlmkpjoahhmg'
$impostor = New-PwaFixture 'devstack.local-EEEE1234' 'knlgfgpioblkmdmmnajdhlmkpjoahhmg'
$noScheme = New-PwaFixture 'devstack.local-01234567' 'onaepklmjokdbcpklnlobddmigncphki'
$noScheme.Manifest.Package.Applications.Application.Extensions.Extension.Protocol.SetAttribute('Name', 'web+other')
$otherEdge = New-PwaFixture 'devstack.local-ABCDEFAB' 'onaepklmjokdbcpklnlobddmigncphki'
$otherEdge.Manifest.Package.Dependencies.HostRuntimeDependency.SetAttribute('Name', 'Microsoft.MicrosoftEdge.Beta')
$duplicate = New-PwaFixture 'devstack.local-00000000' 'onaepklmjokdbcpklnlobddmigncphki'
$unavailable = New-PwaFixture 'devstack.local-AAAAAAAA' 'onaepklmjokdbcpklnlobddmigncphki'
$unavailable.Status = 'Tampered'
$mismatched = New-PwaFixture 'devstack.local-33333333' 'onaepklmjokdbcpklnlobddmigncphki'
$mismatched.PackageFamilyName = $duplicate.PackageFamilyName
$resolvedPfn = & {
    # Do not let platform package mocks escape into the installer tests.
    function Get-AppxPackage([string]$Name) {
        if ($Name -cne 'devstack.local-*') { throw 'Query must be scoped to the canonical AppX name' }
        $packages
    }
    function Get-AppxPackageManifest([string]$Package) {
        $picked = @($packages | Where-Object PackageFullName -ceq $Package)
        if ($picked.Count -ne 1) { throw 'Mock manifest package ambiguous' }
        return $picked[0].Manifest
    }
    $packages = @()
    Assert-True ($null -eq (Get-DevStackCanonicalPwaTarget)) 'No PWA must use HTTPS'
    $packages = @($legacyPwa, $impostor, $noScheme, $otherEdge, $unavailable, $mismatched)
    Assert-True ($null -eq (Get-DevStackCanonicalPwaTarget)) 'Old or unverifiable PWA must use HTTPS'
    $packages = @($legacyPwa, $localPwa)
    Assert-True ((Get-DevStackCanonicalPwaTarget) -ceq $localPwa.PackageFamilyName) 'Both origins installed: use only exact canonical PFN'
    $packages = @($localPwa, $duplicate)
    Assert-True ($null -eq (Get-DevStackCanonicalPwaTarget)) 'Ambiguous canonical package must use HTTPS'
    $packages = @($localPwa)
    Get-DevStackCanonicalPwaTarget
}
Assert-True ($resolvedPfn -ceq $localPwa.PackageFamilyName) 'Verified standalone canonical PWA'

$cases = @(
    @{ category = 'mail'; id = 'mail-AbCdEf0123456789AaBbCc'; route = '/mail/AbCdEf0123456789AaBbCc' },
    @{ category = 'mail'; id = ('batch-' + ('0' * 32)); route = '/mail' },
    @{ category = 'project'; id = ('op-' + ('a' * 32)); route = '/projects' },
    @{ category = 'installer'; id = ('job-' + ('b' * 32)); route = '/projects' },
    @{ category = 'service'; id = ('service-' + ('c' * 32)); route = '/dashboard' },
    @{ category = 'settings'; id = ('op-' + ('d' * 32)); route = '/settings' }
)
foreach ($case in $cases) {
    $event = [pscustomobject]@{ category = $case.category; id = $case.id; kind = 'info' }
    $suffix = $case.route + '?notice=' + $case.id
    [xml]$toast = New-DevStackToastXml $event $panel
    Assert-True ($toast.toast.activationType -ceq 'protocol') 'Windows HTTPS links require protocol activation'
    Assert-True ($toast.toast.launch -ceq ('https://devstack.local/#' + $suffix)) "Incorrect HTTPS event activation: $suffix"
    Assert-True (-not $toast.toast.HasAttribute('protocolActivationTargetApplicationPfn')) 'HTTPS fallback must not set any PFN'
    [xml]$targetedToast = New-DevStackToastXml $event $panel $resolvedPfn
    Assert-True ($targetedToast.toast.activationType -ceq 'protocol') 'Expected WinRT protocol activation'
    Assert-True ($targetedToast.toast.launch -ceq ('web+devstack://open' + $suffix)) "Protocol activation lost the exact route or notice ID: $suffix"
    Assert-True ($targetedToast.toast.GetAttribute('protocolActivationTargetApplicationPfn') -ceq $localPwa.PackageFamilyName) 'Only launch the verified canonical PFN'
    [xml]$invalidTarget = New-DevStackToastXml $event $panel $legacyPwa.PackageFamilyName
    Assert-True ($invalidTarget.toast.launch -ceq $toast.toast.launch) 'Do not emit an unqualified protocol or target an old PFN'
    Assert-True ($null -eq $toast.SelectSingleNode('/toast/actions')) 'WinRT toast must not contain alternate origins or extra actions'
    Assert-Rejected { New-DevStackToastXml $event (Select-DevStackPanelHost $legacy) } 'Missing canonical enrollment must not emit a toast with a legacy address'
    Assert-Rejected { New-DevStackToastXml $event 'devstack.test' } 'No legacy panel fallback'
    Assert-Rejected { New-DevStackToastXml $event 'untrusted.example' } 'Arbitrary target'
}
# Do not read or modify browser/Windows protocol defaults.
Assert-True (-not $ast.Find({ param($node)
    $node -is [Management.Automation.Language.StringConstantExpressionAst] -and
        $node.Value.Contains('UrlAssociations\')
}, $true)) 'New WinRT notices must not consult or change default protocol associations'
Write-Output 'Exact canonical PWA target or HTTPS activation; routes and notice IDs preserved: OK.'

$installer = Join-Path $PSScriptRoot 'install-local-notifications.ps1'
$packageInstaller = Join-Path $PackageRoot 'windows\install-local-notifications.ps1'
$root = 'C:\DevStack'
$component = Join-Path $root 'LocalNotifications'
$launcher = Join-Path $component 'DevStack.Notifications.exe'
$installedScript = Join-Path $component 'show-local-notification.ps1'
$legacyRoot = Join-Path $env:LOCALAPPDATA 'DevStack'
$legacy = Join-Path $legacyRoot 'LocalNotifications'
$registration = 'HKCU:\Software\Classes\AppUserModelId\DevStack.LocalNotifications'
$settings = 'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Notifications\Settings\DevStack.LocalNotifications'
foreach ($path in @($root, $legacyRoot, $registration, $settings)) {
    Assert-True (-not (Test-Path -LiteralPath $path)) "Existing non-fixture data: $path"
}
$fixtureConfig = Join-Path $root 'Config'
$fixtureWidgets = Join-Path $legacyRoot 'Widgets'
$unexpected = Join-Path $component 'unexpected.txt'
try {
    $signedInSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    Assert-Rejected { & $installer } 'Ordinary install must not create root'
    & $installer -Mode PrepareDirectory -ExpectedUserSid $signedInSid
    & $installer
    Assert-True (Test-Path -LiteralPath $launcher -PathType Leaf) 'Missing compiled launcher'
    Assert-True ((Get-FileHash -LiteralPath $source).Hash -eq (Get-FileHash -LiteralPath $installedScript).Hash) 'Incorrect WinRT script'
    Assert-True ((Get-Acl -LiteralPath $root).AreAccessRulesProtected) 'Root ACL inherits unrelated accounts'
    Assert-True ((Get-ItemProperty -LiteralPath $registration).DisplayName -eq 'DevStack') 'Missing registration'
    $originalHash = (Get-FileHash -LiteralPath $launcher).Hash
    # Unknown component content must never be silently removed.
    Set-Content -LiteralPath $unexpected -Value 'preserve me'
    Assert-Rejected { & $installer } 'Unowned component file'
    Assert-True (Test-Path -LiteralPath $unexpected) 'Unowned file was deleted'
    Assert-True ((Get-FileHash -LiteralPath $launcher).Hash -eq $originalHash) 'Failed update replaced existing launcher'
    Remove-Item -LiteralPath $unexpected
    # Reject a missing binary in a staged package, preserving the old version.
    $built = Join-Path $PackageRoot 'windows\DevStack.Notifications.exe'
    $savedBuilt = "$built.fixture"
    Move-Item -LiteralPath $built -Destination $savedBuilt
    try {
        Assert-Rejected { & $packageInstaller -UseBuiltLauncher } 'Missing packaged binary'
        Assert-True ((Get-FileHash -LiteralPath $launcher).Hash -eq $originalHash) 'Failed staging replaced launcher'
    } finally {
        Move-Item -LiteralPath $savedBuilt -Destination $built
    }
    # Deny writes at the parent itself, even to the runner's elevated
    # account, but leave the existing private component writable.
    # Actual NTFS access test; not a claim of medium-token UAC coverage.
    $savedRootAcl = Get-Acl -LiteralPath $root
    $restrictedRootAcl = Get-Acl -LiteralPath $root
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $deniedRights = [Security.AccessControl.FileSystemRights]::CreateDirectories -bor
        [Security.AccessControl.FileSystemRights]::CreateFiles -bor
        [Security.AccessControl.FileSystemRights]::DeleteSubdirectoriesAndFiles -bor
        [Security.AccessControl.FileSystemRights]::Delete
    $deny = [Security.AccessControl.FileSystemAccessRule]::new(
        $sid, $deniedRights, [Security.AccessControl.AccessControlType]::Deny)
    $restrictedRootAcl.AddAccessRule($deny)
    $denyProbe = Join-Path $root 'root-write-probe'
    $componentBeforeRestriction = Get-Acl -LiteralPath $component
    try {
        Set-Acl -LiteralPath $root -AclObject $restrictedRootAcl
        Assert-Rejected { New-Item -ItemType Directory -Path $denyProbe -ErrorAction Stop } 'Root must reject new children'
        # Separate the fixture's Set-Acl from the installer's behavior.
        Assert-UnchangedAcl $component $componentBeforeRestriction 'Restricting parent changed private component permissions'
        $componentAcl = Get-Acl -LiteralPath $component
        $rootAcl = Get-Acl -LiteralPath $root
        Assert-True $componentAcl.AreAccessRulesProtected 'Private component inherited parent ACL'
        & $packageInstaller -UseBuiltLauncher
        Assert-UnchangedAcl $component $componentAcl 'Update changed stable component ACL'
        Assert-UnchangedAcl $root $rootAcl 'Update changed protected root ACL'
        Assert-True ((Get-FileHash -LiteralPath $launcher).Hash -eq (Get-FileHash -LiteralPath $built).Hash) 'Read-only parent update failed'
        $installedHash = (Get-FileHash -LiteralPath $launcher).Hash
        $scriptHash = (Get-FileHash -LiteralPath $installedScript).Hash
        # Fail after both staged files have been installed.
        $packageScript = Join-Path $PackageRoot 'scripts\windows-local-notification.ps1'
        $savedScript = [IO.File]::ReadAllBytes($packageScript)
        try {
            Set-Content -LiteralPath $packageScript -Value "throw 'fixture registration failure'" -Encoding Ascii
            Assert-Rejected { & $packageInstaller -UseBuiltLauncher } 'Registration failure'
            Assert-True ((Get-FileHash -LiteralPath $launcher).Hash -eq $installedHash) 'Rollback changed launcher'
            Assert-True ((Get-FileHash -LiteralPath $installedScript).Hash -eq $scriptHash) 'Rollback did not restore WinRT script'
            Assert-True (Test-Path -LiteralPath $registration) 'Rollback removed existing registration'
        } finally {
            [IO.File]::WriteAllBytes($packageScript, $savedScript)
        }
        $remaining = @(Get-ChildItem -LiteralPath $component -Force)
        Assert-True ($remaining.Count -eq 2 -and @($remaining | Where-Object { $_.PSIsContainer }).Count -eq 0) 'Staging/backup leftovers'
        Assert-UnchangedAcl $component $componentAcl 'Rollback changed stable component ACL'
        Assert-UnchangedAcl $root $rootAcl 'Rollback changed protected root ACL'
        Assert-Rejected { New-Item -ItemType Directory -Path $denyProbe -ErrorAction Stop } 'Parent must still reject new children after update and rollback'
    } finally {
        Set-Acl -LiteralPath $root -AclObject $savedRootAcl
        if (Test-Path -LiteralPath $denyProbe) { Remove-Item -LiteralPath $denyProbe }
    }
    Write-Output 'Stable component update and rollback with denied parent writes: OK.'
    # Simulate the old profile layout, including unrelated widget data.
    . (Join-Path $PSScriptRoot 'windows-layout.ps1')
    [IO.Directory]::CreateDirectory($legacyRoot, (New-DevStackLayoutAcl -Kind LegacyRoot -UserSid $sid)) | Out-Null
    New-Item -ItemType Directory -Path $legacy, $fixtureWidgets, $fixtureConfig | Out-Null
    Copy-Item -LiteralPath $launcher, $installedScript -Destination $legacy
    Set-Content -LiteralPath (Join-Path $fixtureWidgets 'keep.txt') -Value 'widget data'
    Set-Content -LiteralPath (Join-Path $fixtureConfig 'keep.txt') -Value 'other component'
    & $packageInstaller -UseBuiltLauncher
    Assert-True (Test-Path -LiteralPath $legacy) 'Legacy was deleted before transport switch'
    Assert-True ((Get-FileHash -LiteralPath $launcher).Hash -eq (Get-FileHash -LiteralPath $built).Hash) 'Packaged launcher not installed'
    & $installer -Mode CleanupLegacy
    Assert-True (-not (Test-Path -LiteralPath $legacy)) 'Legacy component not cleaned up'
    Assert-True (Test-Path -LiteralPath (Join-Path $fixtureWidgets 'keep.txt')) 'Widget data lost'
    Assert-True (Test-Path -LiteralPath $registration) 'Cleanup removed registration'
    # Win32 wildcard matching for "name.*" may include "name" with no
    # extension. Check exact allowed children, including unexpected files,
    # and report actual leftovers rather than relying on provider filtering.
    $leftovers = @(Get-ChildItem -LiteralPath $root -Force | Where-Object {
        $_.Name -notin @('LocalNotifications', 'Config')
    })
    if ($leftovers.Count -ne 0) {
        throw ('Abandoned staging or backup entries: ' + (($leftovers | Select-Object -ExpandProperty Name) -join ', '))
    }
    & $installer -Mode Uninstall
    & $installer -Mode Uninstall
    Assert-True (-not (Test-Path -LiteralPath $component)) 'Component not removed'
    Assert-True (-not (Test-Path -LiteralPath $registration)) 'Registration not removed'
    Assert-True (-not (Test-Path -LiteralPath $settings)) 'Notification settings not removed'
    Assert-True (Test-Path -LiteralPath (Join-Path $fixtureConfig 'keep.txt')) 'Unrelated component lost'
    Assert-True (Test-Path -LiteralPath (Join-Path $fixtureWidgets 'keep.txt')) 'Widget data lost during uninstall'
    Write-Output 'Windows install, update, safe failed staging, legacy cleanup and uninstall: OK.'
} finally {
    if (Test-Path -LiteralPath $unexpected) { Remove-Item -LiteralPath $unexpected }
    & $installer -Mode Uninstall
    foreach ($fixture in @($fixtureConfig, $fixtureWidgets)) {
        if (Test-Path -LiteralPath (Join-Path $fixture 'keep.txt')) {
            Remove-Item -LiteralPath (Join-Path $fixture 'keep.txt')
        }
        if ((Test-Path -LiteralPath $fixture) -and @(Get-ChildItem -LiteralPath $fixture -Force).Count -eq 0) {
            Remove-Item -LiteralPath $fixture
        }
    }
    foreach ($folder in @($root, $legacyRoot)) {
        if ((Test-Path -LiteralPath $folder) -and @(Get-ChildItem -LiteralPath $folder -Force).Count -eq 0) {
            Remove-Item -LiteralPath $folder
        }
    }
}
