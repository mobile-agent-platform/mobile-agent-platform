# Windows 10/11 source build and verification

This guide builds the optional Mobile Agent Platform Companion from source on Windows 10/11 x64. The repository does not include Android SDK binaries or a prebuilt installer.

## Prerequisites

- Python 3.12 x64 with the Python Launcher or `python.exe` on `PATH`
- Inno Setup 6
- Official Android SDK Platform-Tools for Windows, downloaded separately from the Android developer site
- PowerShell 5.1 or later

Verify the Platform-Tools download using the checksum published with the download or your organization’s approved software verification process. Do not commit the extracted directory.

## Build

From PowerShell at the repository root:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
& .\mobile_agent_platform\companion\build-windows.ps1 `
  -VendorPlatformTools "C:\path\to\platform-tools"
```

If Inno Setup is not discovered automatically, also pass `-InnoSetupCompiler` with the full path to `ISCC.exe`.

The script creates an isolated build environment, validates Python 3.12 x64, builds the one-directory companion, copies the supplied Platform-Tools, smoke-tests the executable, and creates `dist\installer\Mobile-Agent-Platform-Setup-0.1.0.exe`.

## Verification

1. Install for the current Windows user; administrator rights should not be requested.
2. Launch the companion and confirm the local web workspace opens.
3. Connect exactly one USB-debug-enabled Android test device and confirm it is detected.
4. Configure a model provider with a test-only credential, run a harmless prompt, then remove the credential by closing the application.
5. Generate a neutral workbook with `python examples\create_example_suite.py` and run it against a non-sensitive test device.
6. Confirm run output does not contain the API key or an unredacted device serial.
7. Install the same version again and confirm program files are replaced while the local data directory remains intact.

Never publish generated screenshots, test workbooks, logs, or diagnostics until they have been reviewed for credentials, identifiers, and personal data.
