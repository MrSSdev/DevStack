# Fixed, read-only WSL Interop probe. The Linux helper invokes only this query.
function Get-DevStackWidgetRegistration {
    try {
        $packages = @(Get-AppxPackage -Name 'MrSSdev.DevStack.Widgets' -PackageTypeFilter Main -ErrorAction Stop)
    } catch { return 'unavailable' }
    if ($packages.Count -eq 0) { return 'absent' }
    if ($packages.Count -ne 1 -or $packages[0].Name -cne 'MrSSdev.DevStack.Widgets' -or
        $packages[0].Publisher -cne 'CN=DevStack Widgets Development' -or
        [string]$packages[0].Status -cne 'Ok') { return 'unavailable' }
    $version = [string]$packages[0].Version
    if ($version -cnotmatch '\A(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){3}\z' -or
        @($version.Split('.') | Where-Object { [int]$_ -gt 65535 }).Count -ne 0) { return 'unavailable' }
    return "installed $version"
}

function Read-DevStackWidgetRegistration {
    $ErrorActionPreference = 'Stop'
    try {
        $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
        $principal = [Security.Principal.WindowsPrincipal]::new($identity)
        $interactive = [Security.Principal.SecurityIdentifier]::new('S-1-5-4')
        if (-not $principal.IsInRole($interactive) -or $identity.IsSystem -or
            $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { return 'unavailable' }
        Import-Module (Join-Path $PSHOME 'Modules\Appx\Appx.psd1') -ErrorAction Stop
        Get-DevStackWidgetRegistration
    } catch { 'unavailable' }
}
