# Start in a separate pwsh process. Only test accounts/files and diagnostic media.
$ErrorActionPreference='Stop'
$root=(Resolve-Path -LiteralPath $PSScriptRoot).Path
if ([IO.Path]::GetPathRoot($root) -ne 'E:\') { throw 'Use the independent E: project checkout.' }
$qa = 'E:\sip-qa\community-native-check-' + [guid]::NewGuid().ToString('N').Substring(0,10)
$env:TMP = $env:TEMP = $env:TMPDIR = $qa
$env:HOME = $env:USERPROFILE = "$qa\home"
$env:APPDATA = "$qa\roaming"
$env:LOCALAPPDATA = "$qa\local"
$env:XDG_CACHE_HOME = "$qa\cache"
$env:NODE_COMPILE_CACHE = "$qa\node"
$env:npm_config_cache = "$qa\npm"
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONNOUSERSITE = '1'
$env:PYTHONUTF8 = '1'
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD='1'
$env:PYTHONPATH = "$root\backend;$root;$root\tests"
$env:SIP_COMMUNITY_HOME = "$qa\data"
$env:CODEX_HOME = "$qa\codex"
$env:CODEBUDDY_CONFIG_DIR = "$qa\codebuddy"
$env:PLAYWRIGHT_BROWSERS_PATH="$qa\pw"
$env:SUPERIP_DATA_DIR="$qa\fixture"
New-Item -ItemType Directory -Path $qa,$env:HOME,$env:APPDATA,$env:LOCALAPPDATA | Out-Null
Write-Output "QA directory $qa"
Push-Location $root
try {
    $cases=@('tests/test_community_native.py','tests/test_personal_providers.py','tests/test_motiongit_guide.py','tests/test_motion_import.py','tests/test_acquisition.py','tests/test_lead_actions.py','tests/test_workbuddy_key.py','tests/test_unified_media.py')
    $parallel=@()
    $cases += 'tests/test_lead_xhs.py'
    $cases += @('tests/test_viral_analysis.py','tests/test_viral_replica.py','tests/test_viral_cli.py','tests/test_viral_handoff.py')
    $cases += @('tests/test_attribution.py','tests/test_attribution_sources.py','tests/test_viral_readiness.py')
    & "$root\.venv\Scripts\python.exe" -B -u -m pytest @parallel -v @cases --tb=short --basetemp "$qa\tests" -o "cache_dir=$qa\cache" --junitxml "$qa\results.xml" 2>&1 | Tee-Object -FilePath "$qa\tests.log"
    if ($LASTEXITCODE) {throw 'Check test failures in the QA directory.'}
} finally {
    Pop-Location
}
