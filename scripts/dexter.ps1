<#
.SYNOPSIS
Turns the local Dexter-1 server on and off, for example to free the GPU for a game.

.DESCRIPTION
  dexter.ps1           Toggles: stops the server when it runs, starts it when it does not.
  dexter.ps1 off       Stops the server. Its GPU memory is freed, and an open Dexter session ends with it,
                       which also stops that session's screen capture and mouse watch.
  dexter.ps1 on        Starts the server in a minimised window and waits until it listens.
  dexter.ps1 status    Says whether the server runs, and how much GPU memory it holds.

The server loads the model before it listens, so a server is found by its command line (dexter-server serve with
this port), not only by the port: a server that is still loading counts as on, and off or a toggle stops it.
While the server is off, the MCP stays registered but cannot open a session. Only a process whose command line
runs dexter-server is ever stopped; anything else on the port is left alone.

.EXAMPLE
powershell -NoProfile -ExecutionPolicy Bypass -File C:\path\to\dexter\scripts\dexter.ps1 off
#>
param(
    [ValidateSet("toggle", "on", "off", "status")]
    [string]$Action = "toggle",
    [ValidateRange(1, 65535)]
    [int]$Port = 8765,
    [string]$Device = "cuda:0",
    [string]$Server = (Join-Path (Split-Path -Parent $PSScriptRoot) "server\.venv\Scripts\dexter-server.exe"),
    [ValidateRange(0, 3600)]
    [int]$WaitSeconds = 300,
    [switch]$DryRun
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$Marker = "dexter-server"

function Get-ListenerIds {
    $connections = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
    return @($connections | ForEach-Object { [int]$_.OwningProcess } | Where-Object { $_ -gt 0 } | Sort-Object -Unique)
}

function Get-ProcessInfo([int]$Id) {
    return Get-CimInstance Win32_Process -Filter "ProcessId=$Id" -ErrorAction SilentlyContinue
}

function Test-DexterServer($Info) {
    return ($null -ne $Info) -and ($null -ne $Info.CommandLine) -and ($Info.CommandLine -like "*$Marker*")
}

# A dexter-server serve for this port, whether it listens yet or is still loading the model.
function Test-ServesPort($Info) {
    if (-not (Test-DexterServer $Info) -or $Info.ProcessId -eq $PID) {
        return $false
    }
    $line = [string]$Info.CommandLine
    return ($line -match '(^|\s)"?serve"?(\s|$)') -and ($line -match "--port[ =]`"?$Port`"?(\s|$)")
}

function Get-ServerProcesses {
    $found = @(Get-CimInstance Win32_Process -Filter "CommandLine LIKE '%$Marker%'" -ErrorAction SilentlyContinue)
    return @($found | Where-Object { Test-ServesPort $_ })
}

# The server runs as dexter-server.exe -> the venv's python.exe -> the real python. Stopping the outermost of those
# stops the whole chain, so its console window closes too.
function Get-ServerRoot([int]$Id) {
    $root = Get-ProcessInfo $Id
    for ($depth = 0; $depth -lt 8; $depth++) {
        $parent = Get-ProcessInfo ([int]$root.ParentProcessId)
        if (-not (Test-DexterServer $parent) -or $parent.ProcessId -eq $root.ProcessId) {
            break
        }
        $root = $parent
    }
    return $root
}

function Get-ServerState {
    $servers = @(Get-ServerProcesses)
    $listening = $false
    $others = @()
    foreach ($id in @(Get-ListenerIds)) {
        if (@($servers | Where-Object { [int]$_.ProcessId -eq $id }).Count -gt 0) {
            $listening = $true
            continue
        }
        $info = Get-ProcessInfo $id
        if (Test-DexterServer $info) {
            $servers += $info
            $listening = $true
        }
        elseif ($null -ne $info) {
            $others += $info
        }
        else {
            $others += [pscustomobject]@{ ProcessId = $id; Name = "unknown" }
        }
    }
    return [pscustomobject]@{ Servers = $servers; Listening = $listening; Others = $others }
}

function Get-ServerIds($State) {
    return ($State.Servers | ForEach-Object { $_.ProcessId } | Sort-Object -Unique) -join ", "
}

function Wait-Stopped([int]$Seconds) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        if ((Get-ServerState).Servers.Count -eq 0) {
            return $true
        }
        Start-Sleep -Milliseconds 500
    }
    return (Get-ServerState).Servers.Count -eq 0
}

function Wait-Port([bool]$Listening, [int]$Seconds, $Process) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        if ((@(Get-ListenerIds).Count -gt 0) -eq $Listening) {
            return $true
        }
        if ($null -ne $Process -and $Process.HasExited) {
            return $false
        }
        Start-Sleep -Milliseconds 500
    }
    return (@(Get-ListenerIds).Count -gt 0) -eq $Listening
}

function Get-GpuMemory($Servers) {
    $smi = Get-Command nvidia-smi.exe -ErrorAction SilentlyContinue
    if ($null -eq $smi) {
        return $null
    }
    $ids = @($Servers | ForEach-Object { [string]$_.ProcessId })
    $total = 0
    # Under the Windows display driver model nvidia-smi often reports [N/A] per process; then nothing is shown.
    foreach ($line in & $smi.Source --query-compute-apps=pid,used_memory --format=csv,noheader,nounits 2>$null) {
        $fields = @($line -split ",")
        $used = 0
        if ($fields.Count -ge 2 -and $ids -contains $fields[0].Trim() -and [int]::TryParse($fields[1].Trim(), [ref]$used)) {
            $total += $used
        }
    }
    return $total
}

function Show-Status {
    $state = Get-ServerState
    if ($state.Servers.Count -gt 0) {
        $ids = Get-ServerIds $state
        $memory = Get-GpuMemory $state.Servers
        $gpu = ""
        if ($null -ne $memory -and $memory -gt 0) {
            $gpu = ", holding $memory MiB of GPU memory"
        }
        if ($state.Listening) {
            Write-Output "Dexter-1 is on: the server listens on 127.0.0.1:$Port (process $ids)$gpu."
        }
        else {
            Write-Output "Dexter-1 is starting: the server (process $ids) is loading the model and does not listen on port $Port yet$gpu."
        }
    }
    elseif ($state.Others.Count -gt 0) {
        $names = ($state.Others | ForEach-Object { "$($_.Name) ($($_.ProcessId))" }) -join ", "
        Write-Output "Dexter-1 is off, but port $Port is held by $names, which is not the Dexter server."
    }
    else {
        Write-Output "Dexter-1 is off: nothing listens on port $Port."
    }
}

function Stop-Dexter {
    $state = Get-ServerState
    if ($state.Servers.Count -eq 0) {
        if ($state.Others.Count -gt 0) {
            $names = ($state.Others | ForEach-Object { "$($_.Name) ($($_.ProcessId))" }) -join ", "
            Write-Output "Port $Port is held by $names, which is not the Dexter server. Nothing was stopped."
        }
        else {
            Write-Output "Dexter-1 is already off."
        }
        return
    }
    $roots = @{}
    foreach ($server in $state.Servers) {
        $root = Get-ServerRoot ([int]$server.ProcessId)
        $roots[[int]$root.ProcessId] = $root
    }
    foreach ($root in $roots.Values) {
        if ($DryRun) {
            Write-Output "Would stop process $($root.ProcessId) and its children: $($root.CommandLine)"
            continue
        }
        & cmd.exe /c "taskkill /T /F /PID $($root.ProcessId) >nul 2>&1"
    }
    if ($DryRun) {
        return
    }
    foreach ($server in $state.Servers) {
        Stop-Process -Id $server.ProcessId -Force -ErrorAction SilentlyContinue
    }
    if (-not (Wait-Stopped 20)) {
        throw "The Dexter server (process $(Get-ServerIds (Get-ServerState))) still runs after 20 s."
    }
    if ($state.Listening) {
        Write-Output "Dexter-1 is off. The server stopped and its GPU memory is free."
    }
    else {
        Write-Output "Dexter-1 is off. The server was still loading the model; it stopped and its GPU memory is free."
    }
}

function Start-Dexter {
    $state = Get-ServerState
    if ($state.Servers.Count -gt 0) {
        if ($state.Listening) {
            Write-Output "Dexter-1 is already on."
        }
        else {
            Write-Output "Dexter-1 is already starting: the server (process $(Get-ServerIds $state)) is loading the model."
        }
        return
    }
    if ($state.Others.Count -gt 0) {
        $names = ($state.Others | ForEach-Object { "$($_.Name) ($($_.ProcessId))" }) -join ", "
        throw "Port $Port is held by $names, so the Dexter server cannot start."
    }
    if (-not (Test-Path -LiteralPath $Server -PathType Leaf)) {
        throw "No server at $Server. Set up the server first (README, GPU on Windows), or pass -Server."
    }
    $arguments = @("serve", "--host", "127.0.0.1", "--port", "$Port", "--device", $Device)
    if ($DryRun) {
        Write-Output "Would start: $Server $($arguments -join ' ')"
        return
    }
    # 8-bit weights by default: about 1.2 GB of GPU memory instead of 2.3 GB. DEXTER_QUANT=none keeps the originals.
    if (-not $env:DEXTER_QUANT) {
        $env:DEXTER_QUANT = "int8"
    }
    $directory = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $Server))
    $process = Start-Process -FilePath $Server -ArgumentList $arguments -WorkingDirectory $directory `
        -WindowStyle Minimized -PassThru
    Write-Output "Starting the Dexter server (process $($process.Id)); loading the model can take a few minutes."
    if ($WaitSeconds -eq 0) {
        return
    }
    if (Wait-Port $true $WaitSeconds $process) {
        Write-Output "Dexter-1 is on: the server listens on 127.0.0.1:$Port."
    }
    elseif ($process.HasExited) {
        throw "The Dexter server exited with code $($process.ExitCode) before it listened. Run it by hand to see why."
    }
    else {
        Write-Output "The server is still loading after $WaitSeconds s; its window shows how far it got."
    }
}

try {
    switch ($Action) {
        "status" { Show-Status }
        "off" { Stop-Dexter }
        "on" { Start-Dexter }
        "toggle" {
            if ((Get-ServerState).Servers.Count -gt 0) {
                Stop-Dexter
            }
            else {
                Start-Dexter
            }
        }
    }
}
catch {
    Write-Output "dexter: $($_.Exception.Message)"
    exit 1
}
