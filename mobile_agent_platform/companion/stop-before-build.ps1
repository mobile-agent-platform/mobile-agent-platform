param(
    [int]$WaitSeconds = 12
)

$ErrorActionPreference = "Stop"
$CompanionDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root = Split-Path -Parent $CompanionDir
$DistDir = [System.IO.Path]::GetFullPath((Join-Path $Root "dist\MobileAgentPlatformCompanion")).TrimEnd("\")
$BuildVenv = [System.IO.Path]::GetFullPath((Join-Path $CompanionDir ".build-venv")).TrimEnd("\")

if ($DistDir.Length -lt 10 -or -not $DistDir.EndsWith("MobileAgentPlatformCompanion", [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Refusing to stop processes because the dist path is unexpected: $DistDir"
}

function Test-PathInside {
    param(
        [string]$Candidate,
        [string]$Parent
    )
    if (-not $Candidate) { return $false }
    try {
        $FullCandidate = [System.IO.Path]::GetFullPath($Candidate)
        $Prefix = $Parent.TrimEnd("\") + "\"
        return $FullCandidate.StartsWith($Prefix, [System.StringComparison]::OrdinalIgnoreCase)
    }
    catch {
        return $false
    }
}

function Get-MobileAgentPlatformDistProcesses {
    $Matches = @()
    try {
        $Matches = @(Get-CimInstance Win32_Process -ErrorAction Stop | ForEach-Object {
            if ((Test-PathInside $_.ExecutablePath $DistDir) -or (Test-PathInside $_.ExecutablePath $BuildVenv)) {
                [PSCustomObject]@{
                    Id = [int]$_.ProcessId
                    Name = [string]$_.Name
                    Path = [string]$_.ExecutablePath
                }
            }
        })
    }
    catch {
        Write-Warning "Unable to query Win32_Process; falling back to Get-Process: $($_.Exception.Message)"
        $Matches = @(Get-Process -ErrorAction SilentlyContinue | ForEach-Object {
            $ProcessPath = $null
            try { $ProcessPath = $_.Path } catch { $ProcessPath = $null }
            if ((Test-PathInside $ProcessPath $DistDir) -or (Test-PathInside $ProcessPath $BuildVenv)) {
                [PSCustomObject]@{
                    Id = [int]$_.Id
                    Name = [string]$_.ProcessName
                    Path = [string]$ProcessPath
                }
            }
        })
    }
    return @($Matches | Sort-Object Id -Unique)
}

function Get-AdbProcesses {
    return @(Get-Process -Name "adb" -ErrorAction SilentlyContinue | ForEach-Object {
        $ProcessPath = $null
        try { $ProcessPath = $_.Path } catch { $ProcessPath = "[unavailable]" }
        [PSCustomObject]@{
            Id = [int]$_.Id
            Name = [string]$_.ProcessName
            Path = [string]$ProcessPath
        }
    })
}

function Test-FileUnlocked {
    param([string]$Path)
    if (-not (Test-Path $Path -PathType Leaf)) { return $true }
    $Stream = $null
    try {
        $Stream = [System.IO.File]::Open(
            $Path,
            [System.IO.FileMode]::Open,
            [System.IO.FileAccess]::Read,
            [System.IO.FileShare]::None
        )
        return $true
    }
    catch {
        return $false
    }
    finally {
        if ($null -ne $Stream) { $Stream.Dispose() }
    }
}

Write-Host "Preparing a clean Windows build..."
Write-Host "Only processes whose executable is inside one of these directories will be force-stopped:"
Write-Host "  $DistDir"
Write-Host "  $BuildVenv"
Write-Host "All adb.exe processes for the current Windows user will also be stopped."

# Stop the Companion first so it cannot restart its bundled adb while cleanup is running.
$Initial = @(Get-MobileAgentPlatformDistProcesses)
$CompanionProcesses = @($Initial | Where-Object { $_.Name -like "MobileAgentPlatformCompanion*" })
foreach ($Process in $CompanionProcesses) {
    Write-Host "Stopping $($Process.Name) (PID $($Process.Id))"
    Stop-Process -Id $Process.Id -Force -ErrorAction SilentlyContinue
}

$Deadline = (Get-Date).AddSeconds([Math]::Max(1, $WaitSeconds))
do {
    $RemainingManaged = @(Get-MobileAgentPlatformDistProcesses)
    $RemainingAdb = @(Get-AdbProcesses)
    foreach ($Process in $RemainingManaged) {
        Write-Host "Stopping managed build process $($Process.Name) (PID $($Process.Id))"
        Stop-Process -Id $Process.Id -Force -ErrorAction SilentlyContinue
    }
    foreach ($Process in $RemainingAdb) {
        Write-Host "Stopping ADB process $($Process.Name) (PID $($Process.Id))"
        Stop-Process -Id $Process.Id -Force -ErrorAction SilentlyContinue
    }
    if ($RemainingManaged.Count -eq 0 -and $RemainingAdb.Count -eq 0) { break }
    Start-Sleep -Milliseconds 300
} while ((Get-Date) -lt $Deadline)

$RemainingManaged = @(Get-MobileAgentPlatformDistProcesses)
$RemainingAdb = @(Get-AdbProcesses)
$Remaining = @($RemainingManaged) + @($RemainingAdb)
$Remaining = @($Remaining | Sort-Object Id -Unique)
if ($Remaining.Count -gt 0) {
    $Summary = ($Remaining | ForEach-Object { "$($_.Name) (PID $($_.Id), $($_.Path))" }) -join ", "
    throw "Build cleanup targets are still running: $Summary. Close them in Task Manager, then rerun this script."
}

$OldBundledAdb = Join-Path $DistDir "platform-tools\adb.exe"
while (-not (Test-FileUnlocked $OldBundledAdb) -and (Get-Date) -lt $Deadline) {
    Start-Sleep -Milliseconds 300
}
if (-not (Test-FileUnlocked $OldBundledAdb)) {
    throw "The previous bundled adb.exe is still locked: $OldBundledAdb. Close Android Studio, Explorer previews, and security scan windows, then rerun this script."
}

Write-Host "Build preflight completed. The previous dist directory is no longer in use."
