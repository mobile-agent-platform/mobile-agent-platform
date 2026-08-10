param(
    [string]$PythonCommand = "py",
    [string]$VendorPlatformTools = "",
    [string]$InnoSetupCompiler = ""
)

$ErrorActionPreference = "Stop"
$CompanionDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root = Split-Path -Parent $CompanionDir
$BuildVenv = Join-Path $CompanionDir ".build-venv"
$VendorDir = if ($VendorPlatformTools) { $VendorPlatformTools } else { Join-Path $CompanionDir "vendor\platform-tools" }
$AdbExe = Join-Path $VendorDir "adb.exe"
$DistDir = Join-Path $Root "dist\MobileAgentPlatformCompanion"
$StopBeforeBuild = Join-Path $CompanionDir "stop-before-build.ps1"
$InstallerScript = Join-Path $CompanionDir "installer.iss"
$VersionFile = Join-Path $Root "agent\build_version.py"
$VersionSource = Get-Content $VersionFile -Raw
$VersionMatch = [regex]::Match($VersionSource, 'APP_VERSION\s*=\s*"(\d+\.\d+\.\d+)"')
if (-not $VersionMatch.Success) {
    throw "A three-part APP_VERSION was not found in: $VersionFile"
}
$Version = $VersionMatch.Groups[1].Value
$InstallerDir = Join-Path $Root "dist\installer"
$InstallerExe = Join-Path $InstallerDir "Mobile-Agent-Platform-Setup-$Version.exe"

function Assert-NativeSuccess {
    param(
        [string]$Step,
        [int]$ExitCode
    )
    if ($ExitCode -ne 0) {
        throw "$Step failed with exit code $ExitCode. Review the command output above."
    }
}

function Resolve-PythonBootstrap {
    param([string]$RequestedCommand)

    $Resolved = Get-Command $RequestedCommand -ErrorAction SilentlyContinue
    if ($Resolved) {
        $SelectorArgs = @()
        if ($RequestedCommand -eq "py" -or $Resolved.Name -eq "py.exe") {
            $SelectorArgs = @("-3.12")
        }
        return @{
            Command = $RequestedCommand
            SelectorArgs = $SelectorArgs
        }
    }
    if ($RequestedCommand -eq "py") {
        $Fallback = Get-Command "python" -ErrorAction SilentlyContinue
        if ($Fallback) {
            Write-Host "Python Launcher (py.exe) was not found; using python.exe and validating its version."
            return @{ Command = "python"; SelectorArgs = @() }
        }
    }
    throw "Python command was not found: $RequestedCommand. Install Python 3.12 x64 and enable the Python Launcher or PATH option."
}

function Resolve-InnoSetupCompiler {
    param([string]$RequestedPath)

    if ($RequestedPath) {
        if (Test-Path $RequestedPath -PathType Leaf) {
            return (Resolve-Path $RequestedPath).Path
        }
        throw "Inno Setup compiler was not found: $RequestedPath"
    }

    $OnPath = Get-Command "ISCC.exe" -ErrorAction SilentlyContinue
    if ($OnPath) {
        return $OnPath.Source
    }

    $Candidates = @(
        (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
        (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe")
    ) | Where-Object { $_ -and (Test-Path $_ -PathType Leaf) }
    if ($Candidates.Count -gt 0) {
        # When PowerShell finds exactly one path, pipeline unrolling turns the
        # result into a scalar string. Indexing that string returns only "C".
        # Wrap it back into an array before selecting the first path.
        $FirstCandidate = @($Candidates)[0]
        return [string]$FirstCandidate
    }

    throw "Inno Setup 6 is required to create Setup.exe. Install it, or pass -InnoSetupCompiler with the full path to ISCC.exe."
}

if ([System.Environment]::OSVersion.Platform -ne [System.PlatformID]::Win32NT) {
    throw "Mobile Agent Platform must be built on Windows 10/11 x64."
}
if (-not (Test-Path $AdbExe)) {
    throw "Android SDK Platform-Tools are missing. Download the official Windows archive from developer.android.com, verify it, and pass its extracted directory with -VendorPlatformTools."
}
if (-not (Test-Path $StopBeforeBuild)) {
    throw "Build preflight script is missing: $StopBeforeBuild"
}
if (-not (Test-Path $InstallerScript)) {
    throw "Inno Setup script is missing: $InstallerScript"
}
# PyInstaller must delete the previous one-dir output. Stop executables loaded from the exact
# dist/build directories and stop adb.exe before checking for remaining file locks.
& $StopBeforeBuild

$RunningFromDist = @(Get-Process -Name "Mobile Agent PlatformCompanion", "adb" -ErrorAction SilentlyContinue | Where-Object {
    try { $_.Path -and $_.Path.StartsWith($DistDir, [System.StringComparison]::OrdinalIgnoreCase) }
    catch { $false }
})
if ($RunningFromDist.Count -gt 0) {
    $ProcessSummary = ($RunningFromDist | ForEach-Object { "$($_.ProcessName) (PID $($_.Id))" }) -join ", "
    throw "Close processes running from the previous dist directory before building: $ProcessSummary"
}

$PythonBootstrap = Resolve-PythonBootstrap $PythonCommand
$PythonBootstrapCommand = [string]$PythonBootstrap.Command
$PythonSelectorArgs = @($PythonBootstrap.SelectorArgs)
& $PythonBootstrapCommand @PythonSelectorArgs -m venv $BuildVenv
Assert-NativeSuccess "Create Python 3.12 virtual environment" $LASTEXITCODE
$PythonExe = Join-Path $BuildVenv "Scripts\python.exe"
if (-not (Test-Path $PythonExe)) {
    throw "Python virtual environment was not created: $PythonExe"
}
& $PythonExe -c "import struct, sys; assert sys.version_info[:2] == (3, 12), sys.version; assert struct.calcsize('P') * 8 == 64, 'Python must be x64'; print(sys.version)"
Assert-NativeSuccess "Validate Python 3.12 x64" $LASTEXITCODE
& $PythonExe -m pip install --upgrade pip
Assert-NativeSuccess "Upgrade pip" $LASTEXITCODE
& $PythonExe -m pip install -r (Join-Path $CompanionDir "requirements-windows.txt")
Assert-NativeSuccess "Install Windows build dependencies" $LASTEXITCODE
& $PythonExe -m PyInstaller --noconfirm --clean `
    --distpath (Join-Path $Root "dist") `
    --workpath (Join-Path $CompanionDir "build") `
    (Join-Path $CompanionDir "companion.spec")
Assert-NativeSuccess "Build Mobile Agent Platform with PyInstaller" $LASTEXITCODE

$PlatformDest = Join-Path $DistDir "platform-tools"
New-Item -ItemType Directory -Path $PlatformDest -Force | Out-Null
Copy-Item (Join-Path $VendorDir "*") $PlatformDest -Recurse -Force

$Exe = Join-Path $DistDir "MobileAgentPlatformCompanion.exe"
$RequiredOutputs = @(
    $Exe,
    (Join-Path $PlatformDest "adb.exe"),
    (Join-Path $PlatformDest "AdbWinApi.dll"),
    (Join-Path $PlatformDest "AdbWinUsbApi.dll")
)
$MissingOutputs = @($RequiredOutputs | Where-Object { -not (Test-Path $_ -PathType Leaf) })
if ($MissingOutputs.Count -gt 0) {
    throw "Build failed. Required output is missing: $($MissingOutputs -join ', ')"
}

& $Exe --help
Assert-NativeSuccess "Smoke-test Mobile Agent Platform executable" $LASTEXITCODE

$IsccExe = Resolve-InnoSetupCompiler $InnoSetupCompiler
& $IsccExe "/DMyAppVersion=$Version" $InstallerScript
Assert-NativeSuccess "Build Mobile Agent Platform Setup.exe" $LASTEXITCODE
if (-not (Test-Path $InstallerExe -PathType Leaf)) {
    throw "Installer build failed. Expected output is missing: $InstallerExe"
}

Write-Host "Build completed: $DistDir"
Write-Host "Installer completed: $InstallerExe"
Write-Host "Share this file with testers: $InstallerExe"
Write-Host "The web UI opens automatically and refreshes mobile-agent-platform-diagnose.json in the local data directory."
