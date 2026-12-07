@echo off
rem HTTPS when possible, else HTTP. Force a mode with --https or --http.
setlocal
where uv >nul 2>nul
if errorlevel 1 (
  echo uv is required. Install it from https://docs.astral.sh/uv/getting-started/installation/
  exit /b 1
)
pushd "%~dp0"
if errorlevel 1 exit /b 1
uv sync --locked --extra web --quiet
if errorlevel 1 (
  popd
  exit /b 1
)
uv run --no-sync hdmi-web --tls auto %*
set "hdmi_exit=%errorlevel%"
popd
exit /b %hdmi_exit%
