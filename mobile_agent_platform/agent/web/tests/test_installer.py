from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[3]
COMPANION = PACKAGE_ROOT / "companion"


def test_setup_supports_in_place_per_user_upgrade_without_deleting_user_data():
    script = (COMPANION / "installer.iss").read_text(encoding="utf-8")

    assert 'AppId={{3B12B228-9867-4D26-B530-24B542FA6F0C}' in script
    assert 'DefaultDirName={localappdata}\\Programs\\Mobile Agent Platform' in script
    assert 'PrivilegesRequired=lowest' in script
    assert 'CloseApplications=force' in script
    assert '[UninstallDelete]' not in script
    assert '{localappdata}\\Mobile Agent Platform\\Companion' not in script


def test_setup_and_runtime_release_version_are_0_1_0():
    script = (COMPANION / "installer.iss").read_text(encoding="utf-8")
    version_module = (PACKAGE_ROOT / "agent" / "build_version.py").read_text(encoding="utf-8")

    assert '#error MyAppVersion must be supplied by build-windows.ps1' in script
    assert 'APP_VERSION = "0.1.0"' in version_module
    assert 'OutputBaseFilename=Mobile-Agent-Platform-Setup-{#MyAppVersion}' in script


def test_windows_build_produces_and_checks_the_setup_executable():
    build = (COMPANION / "build-windows.ps1").read_text(encoding="utf-8")

    assert 'agent\\build_version.py' in build
    assert 'APP_VERSION\\s*=\\s*"(\\d+\\.\\d+\\.\\d+)"' in build
    assert '"/DMyAppVersion=$Version"' in build
    assert 'Test-Path $InstallerExe -PathType Leaf' in build
    assert '$FirstCandidate = @($Candidates)[0]' in build
    assert 'return [string]$FirstCandidate' in build


def test_windows_build_requires_external_official_platform_tools():
    build = (COMPANION / "build-windows.ps1").read_text(encoding="utf-8")

    assert '[string]$VendorPlatformTools = ""' in build
    assert "developer.android.com" in build
    assert "platform-tools" in build
