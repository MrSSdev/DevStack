# Runs as the developer via WSL Interop. No paths or arguments from the panel.
$ErrorActionPreference = 'Stop'
$launcher = 'C:\AI\launcher\Start-LLM-Vulkan.ps1'
$entry = 'C:\AI\launcher\Uruchom-LLM.cmd'
$expectedEntry = '60ebe5a03b49cabcab0d79ad0cfaa95ba003c8384cbe77409a1507efd7348867'
$server = 'C:\AI\llama.cpp\llama-server.exe'
$expected = '1044712a756fbcfdc71e0319583f01d4c537c6d7293224e551f39e680654f415'

function Start-DevStackQwen {
    $guard = [IO.File]::Open($launcher, 'Open', 'Read', 'Read')
    try {
        $entryGuard = [IO.File]::Open($entry, 'Open', 'Read', 'Read')
        if ((Get-FileHash -InputStream $entryGuard -Algorithm SHA256).Hash -ne $expectedEntry) { throw 'Entry changed' }
        if ((Get-FileHash -InputStream $guard -Algorithm SHA256).Hash -ne $expected) { throw 'Launcher changed' }
        if (Get-Process -Name llama-server -ErrorAction SilentlyContinue) { throw 'Already running' }
        if (Get-NetTCPConnection -State Listen -LocalPort 9931 -ErrorAction SilentlyContinue) { throw 'Port busy' }
        $owner = Start-Process -FilePath "$env:SystemRoot\System32\cmd.exe" -ArgumentList @(
            '/d', '/c', "$entry <NUL"
        ) -WorkingDirectory 'C:\AI\launcher' -PassThru
        for ($i = 0; $i -lt 20; $i++) {
            if ($owner.HasExited) { throw 'Launcher exited' }
            $shell = @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$($owner.Id) AND Name='powershell.exe'")
            $child = @()
            if ($shell.Count -eq 1 -and $shell[0].ExecutablePath -eq "$PSHOME\powershell.exe") {
                $child = @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$($shell[0].ProcessId) AND Name='llama-server.exe'")
            }
            if ($child.Count -eq 1 -and $child[0].ExecutablePath -eq $server) {
                $process = Get-Process -Id $child[0].ProcessId
                if ($process.Path -ne $server -or $process.StartTime -lt $owner.StartTime) { throw 'Unknown server' }
                return "started $($process.Id) $($process.StartTime.ToUniversalTime().Ticks)"
            }
            Start-Sleep -Milliseconds 150
        }
        throw 'No server receipt'
    } finally { if ($entryGuard) { $entryGuard.Dispose() }; $guard.Dispose() }
}

function Stop-DevStackQwen([int]$ServerId, [long]$Started) {
    $process = Get-Process -Id $ServerId
    # Hold the original process object while verifying its start time and endpoint.
    $handle = $process.SafeHandle
    $listener = @(Get-NetTCPConnection -State Listen -LocalPort 9931)
    if ($handle.IsInvalid -or $process.Path -ne $server -or
        $process.StartTime.ToUniversalTime().Ticks -ne $Started -or $listener.Count -ne 1 -or
        $listener[0].OwningProcess -ne $ServerId -or $listener[0].LocalAddress -ne '127.0.0.1') {
        throw 'Identity mismatch'
    }
    if ($process.HasExited) { throw 'Already exited' }
    $process.Kill()
    if (!$process.WaitForExit(3000)) { throw 'Exit unconfirmed' }
    return 'stopped'
}
