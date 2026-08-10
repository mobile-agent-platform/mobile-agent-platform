@echo off
setlocal
cd /d "%~dp0"

echo Mobile Agent Platform Windows build launcher
echo PowerShell execution policy is bypassed only for this child process.

powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0build-windows.ps1"
set "MOBILE_AGENT_PLATFORM_BUILD_EXIT=%ERRORLEVEL%"

if not "%MOBILE_AGENT_PLATFORM_BUILD_EXIT%"=="0" (
  echo.
  echo Build failed with exit code %MOBILE_AGENT_PLATFORM_BUILD_EXIT%.
  echo Keep this window output and follow E2E-WINDOWS10.md.
) else (
  echo.
  echo Build completed successfully.
  echo The versioned installer is available under ..\dist\installer\Mobile-Agent-Platform-Setup-*.exe.
  echo It can install over the previous Mobile Agent Platform version.
)

exit /b %MOBILE_AGENT_PLATFORM_BUILD_EXIT%
