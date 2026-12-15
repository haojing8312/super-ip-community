@echo off
setlocal
cd /d "%~dp0"
if not exist "E:\" goto missing
set "SIP_COMMUNITY_HOME=E:\super-ip-community-data"
set "SIP_COMMUNITY_PORT=34720"
set "TEMP=%SIP_COMMUNITY_HOME%\temp"
set "TMP=%TEMP%"
set "TMPDIR=%TEMP%"
set "PYTHONPATH=%~dp0backend"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONNOUSERSITE=1"
set "PYTHONUTF8=1"
set "XDG_CACHE_HOME=%SIP_COMMUNITY_HOME%\cache"
set "NODE_COMPILE_CACHE=%XDG_CACHE_HOME%\node"
set "PLAYWRIGHT_BROWSERS_PATH=%XDG_CACHE_HOME%\playwright"
set "WEBVIEW2_USER_DATA_FOLDER=%SIP_COMMUNITY_HOME%\webview2"
set "SUPERIP_LOCAL_PORT=34720"
set "SUPERIP_AGENT_TOKEN="
set "SUPERIP_AGENT_SCENE="
set "SUPERIP_OEM_PROFILE="
set "SUPERIP_DATA_DIR="
set "SUPERIP_WORKDIR_STARTUP_FALLBACK="
set "SUPERIP_TENANT_CONFIG="
set "SUPERIP_CONTROL_BASE_URL=https://community.invalid"
set "SUPERIP_TENANT_ID=0"
if not exist "%TEMP%" mkdir "%TEMP%"
if not exist "%TEMP%" goto missing
if not exist ".venv\Scripts\python.exe" goto missing
if not exist "frontend\dist\index.html" goto missing
".venv\Scripts\python.exe" -B -m superip desktop
if errorlevel 1 goto failed
exit /b 0
:missing
echo Run setup.ps1 from PowerShell on drive E first.
pause
exit /b 1
:failed
echo Community desktop failed to start. Check the local service and runtime.
pause
exit /b 1
