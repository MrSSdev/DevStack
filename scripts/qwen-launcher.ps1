# Fixed developer-only WSL action. The daemon selects a registered file and
# pins both scripts. No uploaded script, caller path or command is evaluated.
$ErrorActionPreference = 'Stop'
$root = 'C:\AI'
$server = 'C:\AI\llama.cpp\llama-server.exe'

function Open-DevStackLauncher([string]$Path, [string]$Expected) {
    if ($Expected -notmatch '^[a-f0-9]{64}$') { throw 'Invalid digest' }
    foreach ($item in @($root, (Split-Path -Parent $Path), $Path)) {
        if ((Get-Item -LiteralPath $item -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw 'Unexpected link'
        }
    }
    $guard = [IO.File]::Open($Path, 'Open', 'Read', 'Read')
    try {
        if ($guard.Length -gt 65536 -or (Get-FileHash -InputStream $guard -Algorithm SHA256).Hash -ne $Expected) {
            throw 'Launcher changed'
        }
        return $guard
    } catch { $guard.Dispose(); throw }
}

function Test-DevStackLlamaExit {
    # A closed console can terminate the child before it opens the HTTP port.
    # A negative HTTP probe alone cannot distinguish this from a slow load.
    if ([Diagnostics.Process]::GetProcessesByName('llama-server').Count -ne 0 -or
        [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners().Port -contains 9931) {
        return 'occupied'
    }
    return 'exited'
}

function Start-DevStackLlama([string]$Encoded) {
    $proof = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($Encoded)) | ConvertFrom-Json
    if ($proof.entry -notmatch '^[a-z0-9][a-z0-9 _.-]{0,117}\.cmd\z') { throw 'Invalid entry' }
    $entry = Join-Path "$root\launcher" $proof.entry
    $guard = $null
    $entryGuard = Open-DevStackLauncher $entry $proof.sha
    try {
        if ($proof.script) {
            if ($proof.script -notmatch '^(configs|launcher)\\[a-z0-9][a-z0-9 _.-]{0,117}\.ps1\z') {
                throw 'Invalid script'
            }
            $guard = Open-DevStackLauncher (Join-Path $root $proof.script) $proof.scriptSha
        }
        if ((Test-DevStackLlamaExit) -ne 'exited') { throw 'Server or port busy' }
        $owner = Start-Process -FilePath "$env:SystemRoot\System32\cmd.exe" -ArgumentList @(
            '/d', '/s', '/c', ('""{0}" <NUL"' -f $entry)
        ) -WorkingDirectory "$root\launcher" -PassThru
        for ($i = 0; $i -lt 20; $i++) {
            if ($owner.HasExited) { throw 'Launcher exited' }
            $parent = $owner.Id
            if ($guard) {
                $shell = @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$parent AND Name='powershell.exe'")
                if ($shell.Count -ne 1 -or $shell[0].ExecutablePath -ne "$PSHOME\powershell.exe") {
                    Start-Sleep -Milliseconds 150
                    continue
                }
                $parent = $shell[0].ProcessId
            }
            $child = @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$parent AND Name='llama-server.exe'")
            if ($child.Count -eq 1 -and $child[0].ExecutablePath -eq $server) {
                $process = Get-Process -Id $child[0].ProcessId
                if ($process.Path -ne $server -or $process.StartTime -lt $owner.StartTime) { throw 'Unknown server' }
                return "started $($process.Id) $($process.StartTime.ToUniversalTime().Ticks)"
            }
            Start-Sleep -Milliseconds 150
        }
        throw 'No server receipt'
    } finally { if ($entryGuard) { $entryGuard.Dispose() }; if ($guard) { $guard.Dispose() } }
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
