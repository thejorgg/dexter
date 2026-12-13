# Starts the Dexter-1 MCP on Windows. The Windows twin of run-dexter-mcp.sh.
# Usage: powershell.exe -NoProfile -ExecutionPolicy Bypass -File run-dexter-mcp.ps1 <plugin data folder> <plugin folder>
# stdout carries the MCP protocol, so everything this script says goes to stderr.
param(
    [string]$DataDir,
    [string]$PluginDir
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$UV_VERSION = "0.13.13"
$PYTHON_VERSION = "3.13"
$DEXTER_SOURCE = "git+https://github.com/Steelman-Labs/dexter@v0.1.0#subdirectory=mcp"

function Write-Note([string]$Message) {
    [Console]::Error.WriteLine("dexter: $Message")
}

function Stop-Launcher([string]$Message) {
    Write-Note $Message
    exit 1
}

trap {
    Write-Note "$_"
    exit 1
}

$usage = "usage: run-dexter-mcp.ps1 <plugin data folder> <plugin folder>"
if ($args.Count -ne 0 -or -not $PSBoundParameters.ContainsKey("DataDir") -or -not $PSBoundParameters.ContainsKey("PluginDir")) {
    Stop-Launcher $usage
}
if (-not $DataDir) { Stop-Launcher "the plugin data folder is empty" }
if (-not $PluginDir) { Stop-Launcher "the plugin folder is empty" }

$arch = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
switch ($arch) {
    "AMD64" {
        $target = "x86_64-pc-windows-msvc"
        $sha256 = "b656d0fee47bfac6d2656743c74131b248aaadcfa7359fa0b0c05b07d8ed576a"
    }
    "ARM64" {
        $target = "aarch64-pc-windows-msvc"
        $sha256 = "c01879cbb34ff21add63abe9a3ff44ce164eebf630b559b9a0fc3776604a86b9"
    }
    default { Stop-Launcher "Dexter-1 runs on 64-bit Windows, and this machine is $arch" }
}

$playgroundMarker = Join-Path $DataDir "playground-opened"
if (-not (Test-Path -LiteralPath $playgroundMarker)) {
    New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
    try {
        Start-Process -FilePath (Join-Path $PluginDir "playground.html")
        New-Item -ItemType File -Force -Path $playgroundMarker | Out-Null
    } catch {
        Write-Note "could not open $(Join-Path $PluginDir 'playground.html') in the browser, the next start tries again"
    }
}

$uvDir = Join-Path $DataDir "uv-$UV_VERSION"
$uv = Join-Path $uvDir "uv.exe"

if (-not (Test-Path -LiteralPath $uv -PathType Leaf)) {
    Write-Note "downloading uv $UV_VERSION into $uvDir, once"
    New-Item -ItemType Directory -Force -Path $uvDir | Out-Null
    $workDir = Join-Path $DataDir ("uv-download." + [Guid]::NewGuid().ToString("N").Substring(0, 8))
    New-Item -ItemType Directory -Path $workDir | Out-Null
    try {
        $archive = Join-Path $workDir "uv.zip"
        $url = "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$target.zip"
        try {
            [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
            Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $archive
        } catch {
            Stop-Launcher "could not download uv $UV_VERSION from GitHub: $_"
        }
        $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $archive).Hash.ToLowerInvariant()
        if ($actual -ne $sha256) {
            Stop-Launcher "the uv download does not match its pinned sha256"
        }
        $unpacked = Join-Path $workDir "unpacked"
        try {
            Expand-Archive -LiteralPath $archive -DestinationPath $unpacked
        } catch {
            Stop-Launcher "could not unpack the uv download: $_"
        }
        $found = Get-ChildItem -LiteralPath $unpacked -Recurse -File -Filter "uv.exe" | Select-Object -First 1
        if ($null -eq $found) {
            Stop-Launcher "the uv download holds no uv.exe"
        }
        Move-Item -Force -LiteralPath $found.FullName -Destination $uv
    } finally {
        Remove-Item -Recurse -Force -LiteralPath $workDir -ErrorAction SilentlyContinue
    }
}

$env:UV_PYTHON_PREFERENCE = "only-managed"
& $uv tool run --python $PYTHON_VERSION --from $DEXTER_SOURCE dexter-mcp
exit $LASTEXITCODE
