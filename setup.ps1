# Run in an independent PowerShell process. No installs into the global Python or Node runtime.
param([switch]$Offline, [string]$Python = '3.12', [string]$CacheRoot = 'E:\super-ip-community-cache')
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath $PSScriptRoot).Path
if ([IO.Path]::GetPathRoot($root) -ne 'E:\') { throw 'Build from the E: repository, not the department junction.' }
if ($CacheRoot -notmatch '^[Ee]:[\\/]') { throw 'CacheRoot must be on E:' }
$cache=[IO.Path]::GetFullPath($CacheRoot)
$env:TMP = $env:TEMP = $env:TMPDIR = "$cache\temp"
$env:PIP_CACHE_DIR = "$cache\pip"
$env:UV_CACHE_DIR = "$cache\uv"
$env:UV_PYTHON_INSTALL_DIR = "$cache\python"
$env:UV_LINK_MODE='copy'
$env:PYTHONDONTWRITEBYTECODE='1'
$env:PYTHONNOUSERSITE='1'
$env:PYTHONUTF8='1'
$env:npm_config_cache = "$cache\npm"
$env:NODE_COMPILE_CACHE = "$cache\node"
$env:PLAYWRIGHT_BROWSERS_PATH = "$cache\pw"
$env:XDG_CACHE_HOME = "$cache\other"
$env:APPDATA = "$cache\roaming"
$env:LOCALAPPDATA = "$cache\local"
$env:HOME = $env:USERPROFILE = "$cache\home"
New-Item -ItemType Directory -Force -Path $env:TEMP,$env:APPDATA,$env:LOCALAPPDATA,$env:HOME | Out-Null
Push-Location $root
try {
    $net = @()
    if ($Offline) { $net += '--offline' }
    if (!(Test-Path -LiteralPath '.venv\Scripts\python.exe')) {
        uv venv --python $Python @net .venv
        if ($LASTEXITCODE) { throw 'Cannot create project environment' }
    }
    uv pip install @net --python .venv\Scripts\python.exe -r requirements.txt
    if ($LASTEXITCODE) { throw 'Python dependency setup failed' }
    if (!$Offline) {
        $env:PLAYWRIGHT_BROWSERS_PATH='E:\super-ip-community-data\cache\playwright'
        $env:PLAYWRIGHT_SKIP_BROWSER_GC='1'
        & .venv\Scripts\python.exe -B -m playwright install --only-shell chromium
        if ($LASTEXITCODE) { Write-Warning 'Could not prepare the HTML template browser. Retry setup when online.' }
    }
    Set-Location frontend
    npm.cmd ci --no-audit --no-fund @net
    if ($LASTEXITCODE) { throw 'Frontend dependency setup failed' }
    npm.cmd run build
    if ($LASTEXITCODE) { throw 'Frontend build failed' }
} finally {
    Pop-Location
}
