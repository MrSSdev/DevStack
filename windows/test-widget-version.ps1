$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../scripts/read-windows-widgets.ps1')

function Get-AppxPackage {
    [CmdletBinding()]
    param([string]$Name,[string]$PackageTypeFilter)
    if ($Name -cne 'MrSSdev.DevStack.Widgets' -or $PackageTypeFilter -cne 'Main' -or
        $PSBoundParameters.ErrorAction -ne 'Stop') { throw 'Unexpected Appx query.' }
    if ($script:readFailed) { throw 'Fixture access error' }
    $script:packages
}

function Assert-Registration([string]$Expected) {
    if ((Get-DevStackWidgetRegistration) -cne $Expected) { throw "Expected $Expected" }
}

$script:readFailed = $false
$script:packages = @()
Assert-Registration 'absent'
$package = [pscustomobject]@{
    Name = 'MrSSdev.DevStack.Widgets'; Publisher = 'CN=DevStack Widgets Development';
    Status = 'Ok'; Version = [Version]'4.12.3.8'
}
$script:packages = @($package)
Assert-Registration 'installed 4.12.3.8'
$package.Version = [Version]'4.12.4.0'
Assert-Registration 'installed 4.12.4.0'
$package.Version = [Version]'4.12.4.65536'
Assert-Registration 'unavailable'
$package.Version = [Version]'4.12.4.0'
$package.Status = 'Tampered'
Assert-Registration 'unavailable'
$package.Status = 'Ok'
$package.Publisher = 'CN=Other'
Assert-Registration 'unavailable'
$package.Publisher = 'CN=DevStack Widgets Development'
$package.Name = 'MrSSdev.Other.Widgets'
Assert-Registration 'unavailable'
$package.Name = 'MrSSdev.DevStack.Widgets'
$script:packages = @($package, $package)
Assert-Registration 'unavailable'
$script:readFailed = $true
Assert-Registration 'unavailable'
Write-Host 'PASS: fixed Windows Appx query, identity and registration result cases (mocked Appx data).'
