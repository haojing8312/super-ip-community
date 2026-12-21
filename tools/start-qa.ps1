# Run in a separate PowerShell 7 process. Never clean an existing data directory.
[CmdletBinding()]
param(
    [ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9_-]{0,31}$')][string]$ProfileName = 'sample',
    [ValidateRange(34860, 34899)][int]$Port = 34860,
    [switch]$CheckOnly
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
if ([IO.Path]::GetPathRoot($root) -ne 'E:\') { throw 'Extract the source to E: before starting QA.' }
$python = Join-Path $root '.venv\Scripts\python.exe'
$web = Join-Path $root 'frontend\dist\index.html'
if (!(Test-Path -LiteralPath $python -PathType Leaf) -or !(Test-Path -LiteralPath $web -PathType Leaf)) {
    throw 'Run setup.ps1 in the source directory first.'
}
$session = Join-Path 'E:\SuperIP-TestData' $ProfileName
$env:SIP_COMMUNITY_HOME = $session
$env:SIP_COMMUNITY_PORT = $env:SUPERIP_LOCAL_PORT = [string]$Port
$env:TMP = $env:TEMP = $env:TMPDIR = Join-Path $session 'temp'
$env:XDG_CACHE_HOME = Join-Path $session 'cache'
$env:WEBVIEW2_USER_DATA_FOLDER = Join-Path $session 'webview2'
$env:NODE_COMPILE_CACHE = Join-Path $env:XDG_CACHE_HOME 'node'
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $env:XDG_CACHE_HOME 'playwright'
$env:PYTHONDONTWRITEBYTECODE = $env:PYTHONNOUSERSITE = $env:PYTHONUTF8 = '1'
$env:PYTHONPATH = Join-Path $root 'backend'
$env:SUPERIP_CONTROL_BASE_URL = 'https://community.invalid'
$env:SUPERIP_TENANT_ID = '0'
$env:SUPERIP_AGENT_TOKEN = $env:SUPERIP_AGENT_SCENE = $env:SUPERIP_OEM_PROFILE = $null
$env:SUPERIP_DATA_DIR = $env:SUPERIP_WORKDIR_STARTUP_FALLBACK = $env:SUPERIP_TENANT_CONFIG = $null
New-Item -ItemType Directory -Force -Path $env:TEMP,$env:XDG_CACHE_HOME | Out-Null
Push-Location $root
try {
    Write-Host "QA data: $session    localhost port: $Port"
    & $python -B -c 'from superip.config import Settings; import os, pathlib; from superip.runtime import local_url; d=Settings.from_env().data_dir.resolve(); expected=pathlib.Path(os.environ["SIP_COMMUNITY_HOME"]).resolve(); assert d.drive.lower()=="e:" and d==expected/"SuperIPWorkbench" and local_url()=="http://127.0.0.1:"+os.environ["SIP_COMMUNITY_PORT"], "Unexpected QA path or port"'
    if ($LASTEXITCODE) { throw 'Could not verify the isolated QA directory or port.' }
    foreach ($tool in 'ffmpeg','ffprobe') {
        if (!(Get-Command $tool -CommandType Application -ErrorAction SilentlyContinue)) {
            Write-Warning "$tool not found. Video tests require it."
        }
    }
    if ($CheckOnly) { Write-Host 'QA configuration OK'; return }
    & $python -B -m superip desktop
    if ($LASTEXITCODE) { throw 'QA desktop exited with an error.' }
} finally {
    Pop-Location
}
