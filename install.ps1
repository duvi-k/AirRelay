[CmdletBinding()]
param(
    # Release folder (or dist-complete\AirRelay) to install from. In the
    # repository, prefer the release built for its current APP_VERSION.
    [string]$Source = "",
    [switch]$Uninstall,
    # With -Uninstall: also delete %APPDATA%\AirRelay and %LOCALAPPDATA%\AirRelay.
    [switch]$PurgeData,
    # Restart Explorer once so the taskbar reads the tray preference the app
    # writes on first start, instead of applying it minutes later.
    [switch]$RestartExplorer,
    # Refuse to install a build that is not code-signed (release channels).
    [switch]$RequireSignature
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$AppName = "AirRelay"
$ProgramDir = Join-Path $env:ProgramFiles $AppName
$ExePath = Join-Path $ProgramDir "$AppName.exe"
$DataDir = Join-Path $env:APPDATA $AppName
$LocalDir = Join-Path $env:LOCALAPPDATA $AppName
$RunKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
$UninstallKey = "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\$AppName"

function Test-Elevated {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    (New-Object Security.Principal.WindowsPrincipal($identity)).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Assert-Elevated {
    if (-not (Test-Elevated)) {
        throw "Run this from an elevated PowerShell (right-click PowerShell > Run as administrator)."
    }
}

function Stop-App {
    $procs = @(Get-Process -Name $AppName -ErrorAction SilentlyContinue)
    if ($procs.Count -eq 0) { return }
    Write-Host "  Running: $($procs.Id -join ', ')"
    # Ask the live instance to quit through its own shutdown path. A forced kill
    # cannot unmute the speakers or remove the tray icon, and the leftover icon
    # is the ghost that makes several icons appear and vanish on hover.
    foreach ($proc in $procs) {
        try {
            Start-Process -FilePath $proc.Path -ArgumentList "--quit" -WindowStyle Hidden -ErrorAction Stop
        }
        catch {
            Write-Host "  Could not ask $($proc.Path) to quit cleanly"
        }
    }
    for ($i = 0; $i -lt 32; $i++) {
        Start-Sleep -Milliseconds 250
        if (-not (Get-Process -Name $AppName -ErrorAction SilentlyContinue)) {
            Write-Host "  Quit cleanly"
            return
        }
    }
    $left = @(Get-Process -Name $AppName -ErrorAction SilentlyContinue)
    if ($left.Count -gt 0) {
        Write-Host "  Clean exit timed out; killing: $($left.Id -join ', ')"
        $left | Stop-Process -Force
        foreach ($proc in $left) { $null = $proc.WaitForExit(5000) }
        Start-Sleep -Milliseconds 600
    }
}

function Find-Source {
    if ($Source) {
        $full = [System.IO.Path]::GetFullPath($Source)
        if (-not (Test-Path -LiteralPath (Join-Path $full "$AppName.exe"))) {
            throw "No $AppName.exe in $full"
        }
        return $full
    }
    # An extracted release ZIP contains this script next to the exe, so it can
    # install itself without the repository layout.
    if (Test-Path -LiteralPath (Join-Path $PSScriptRoot "$AppName.exe")) {
        return $PSScriptRoot
    }
    $releaseRoot = Join-Path $PSScriptRoot "release"
    if (Test-Path -LiteralPath $releaseRoot) {
        $config = Join-Path $PSScriptRoot "src\airrelay\config.py"
        if ((Test-Path -LiteralPath $config) -and
            ((Get-Content -LiteralPath $config -Raw) -match '(?m)^APP_VERSION = "(\d+(?:\.\d+){1,3})"')) {
            $current = Join-Path $releaseRoot "$AppName-$($Matches[1])-win64"
            if (Test-Path -LiteralPath (Join-Path $current "$AppName.exe") -PathType Leaf) {
                return $current
            }
        }
        $newest = Get-ChildItem -LiteralPath $releaseRoot -Directory -Filter "$AppName-*-win64" |
            Where-Object { $_.Name -match '^AirRelay-\d+(\.\d+){1,3}-win64$' } |
            Sort-Object { [version]($_.Name.Split('-')[1]) } -Descending |
            Select-Object -First 1
        if ($newest) { return $newest.FullName }
    }
    $dist = Join-Path $PSScriptRoot "dist-complete\AirRelay"
    if (Test-Path -LiteralPath $dist) { return $dist }
    throw "No build found. Run .\build_release.ps1 first, or pass -Source with a folder that contains $AppName.exe."
}

function Install-ProgramFiles {
    param([string]$From)

    Write-Host "  Installing to $ProgramDir"
    New-Item -ItemType Directory -Force -Path $ProgramDir | Out-Null
    Stop-App

    Copy-Item -LiteralPath (Join-Path $From "$AppName.exe") -Destination $ExePath -Force

    $fromInternal = Join-Path $From "_internal"
    if (Test-Path -LiteralPath $fromInternal) {
        # Mirror so files that disappeared between builds do not linger.
        $copy = Start-Process -FilePath "robocopy.exe" -Wait -PassThru -NoNewWindow -ArgumentList @(
            "`"$fromInternal`"", "`"$(Join-Path $ProgramDir '_internal')`"",
            "/MIR", "/NFL", "/NDL", "/NJH", "/NJS", "/R:2", "/W:1"
        )
        if ($copy.ExitCode -ge 8) {
            throw "Copying _internal failed (robocopy exit $($copy.ExitCode))"
        }
    }
    else {
        Write-Warning "The source has no _internal folder; the exe may not start."
    }

    $readme = Join-Path $From "README.md"
    if (Test-Path -LiteralPath $readme) {
        Copy-Item -LiteralPath $readme -Destination (Join-Path $ProgramDir "README.md") -Force
    }
    foreach ($document in @("LICENSE", "THIRD-PARTY-NOTICES.md")) {
        $path = Join-Path $From $document
        if (Test-Path -LiteralPath $path) {
            Copy-Item -LiteralPath $path -Destination (Join-Path $ProgramDir $document) -Force
        }
    }
    $fromLicenses = Join-Path $From "licenses"
    if (Test-Path -LiteralPath $fromLicenses) {
        $copyLicenses = Start-Process -FilePath "robocopy.exe" -Wait -PassThru -NoNewWindow -ArgumentList @(
            "`"$fromLicenses`"", "`"$(Join-Path $ProgramDir 'licenses')`"",
            "/MIR", "/NFL", "/NDL", "/NJH", "/NJS", "/R:2", "/W:1"
        )
        if ($copyLicenses.ExitCode -ge 8) {
            throw "Copying licenses failed (robocopy exit $($copyLicenses.ExitCode))"
        }
    }
    # Apps & features runs this copy, so the install folder can uninstall itself.
    Copy-Item -LiteralPath $PSCommandPath -Destination (Join-Path $ProgramDir "install.ps1") -Force

    $signature = Get-AuthenticodeSignature -LiteralPath $ExePath
    if ($signature.Status -eq "NotSigned") {
        if ($RequireSignature) {
            throw "$ExePath is not code-signed and -RequireSignature was given."
        }
        Write-Warning "  The program is not code-signed; Windows SmartScreen will warn on first run."
    }
    elseif ($signature.Status -ne "Valid") {
        throw "Signature check failed: $($signature.Status)"
    }
}

function Register-UninstallEntry {
    if (-not (Test-Path -LiteralPath $UninstallKey)) {
        New-Item -Path $UninstallKey -Force | Out-Null
    }
    $version = (Get-Item -LiteralPath $ExePath).VersionInfo.ProductVersion
    $size = (Get-ChildItem -LiteralPath $ProgramDir -Recurse -File |
        Measure-Object -Property Length -Sum).Sum
    $estimatedKb = [int]([math]::Round($size / 1KB))
    $uninstall = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$ProgramDir\install.ps1`" -Uninstall"
    Set-ItemProperty -LiteralPath $UninstallKey -Name DisplayName -Value $AppName
    Set-ItemProperty -LiteralPath $UninstallKey -Name DisplayVersion -Value $version
    Set-ItemProperty -LiteralPath $UninstallKey -Name Publisher -Value $AppName
    Set-ItemProperty -LiteralPath $UninstallKey -Name InstallLocation -Value $ProgramDir
    Set-ItemProperty -LiteralPath $UninstallKey -Name DisplayIcon -Value "$ExePath,0"
    Set-ItemProperty -LiteralPath $UninstallKey -Name UninstallString -Value $uninstall
    Set-ItemProperty -LiteralPath $UninstallKey -Name NoModify -Value 1 -Type DWord
    Set-ItemProperty -LiteralPath $UninstallKey -Name NoRepair -Value 1 -Type DWord
    Set-ItemProperty -LiteralPath $UninstallKey -Name EstimatedSize -Value $estimatedKb -Type DWord
    Write-Host "  Registered in Apps & features (version $version)"
}

function Set-Shortcut {
    param([string]$LinkPath)

    $parent = Split-Path -Parent $LinkPath
    if (-not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Force -Path $parent | Out-Null
    }
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut($LinkPath)
    $link.TargetPath = $ExePath
    $link.WorkingDirectory = $ProgramDir
    $link.Arguments = "--show"
    $link.IconLocation = "$ExePath,0"
    $link.Description = $AppName
    $link.Save()
}

function Sync-Autostart {
    $current = $null
    try {
        $current = (Get-ItemProperty -LiteralPath $RunKey -Name $AppName -ErrorAction Stop).$AppName
    }
    catch {
        $current = $null
    }
    if (-not $current) {
        Write-Host "  Launch at logon is off (turn it on in the app; it will point at the new path)"
        return
    }
    # Keep whatever arguments were there, replace only the executable path.
    $rest = ($current -replace '^\s*"[^"]*"\s*', '').Trim()
    $value = if ($rest) { "`"$ExePath`" $rest" } else { "`"$ExePath`"" }
    Set-ItemProperty -LiteralPath $RunKey -Name $AppName -Value $value
    Write-Host "  Launch at logon now points at $ExePath"
}

function Remove-AirRelayFirewallRules {
    Get-NetFirewallRule -Direction Inbound -ErrorAction SilentlyContinue | ForEach-Object {
        $rule = $_
        $program = ($rule | Get-NetFirewallApplicationFilter).Program
        if (-not $program) { return }
        if ($program -match '\\AirRelay\.exe$') {
            Remove-NetFirewallRule -Name $rule.Name -ErrorAction SilentlyContinue
        }
    }
}

function Set-FirewallRules {
    Remove-AirRelayFirewallRules
    foreach ($protocol in @("TCP", "UDP")) {
        # Profile Any is needed because Windows often classifies home Wi-Fi as
        # Public; LocalSubnet keeps the listening ports reachable only from the
        # local network instead of from anything that can route to this host.
        New-NetFirewallRule -DisplayName "$AppName $protocol-in" -Direction Inbound -Action Allow `
            -Program $ExePath -Protocol $protocol -Profile Any -RemoteAddress LocalSubnet `
            -ErrorAction Stop | Out-Null
        Write-Host "  Firewall allow: $AppName $protocol-in (local subnet)"
    }
}

function Uninstall-App {
    Stop-App
    Write-Host "  Removing launch at logon"
    Remove-ItemProperty -LiteralPath $RunKey -Name $AppName -ErrorAction SilentlyContinue

    Write-Host "  Removing Start Menu shortcuts"
    foreach ($link in @(
        (Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\$AppName.lnk"),
        (Join-Path $env:ProgramData "Microsoft\Windows\Start Menu\Programs\$AppName.lnk")
    )) {
        if (Test-Path -LiteralPath $link) { Remove-Item -LiteralPath $link -Force }
    }

    Write-Host "  Removing firewall rules"
    Remove-AirRelayFirewallRules

    if (Test-Path -LiteralPath $UninstallKey) {
        Write-Host "  Removing the Apps & features entry"
        Remove-Item -LiteralPath $UninstallKey -Recurse -Force
    }

    if (Test-Path -LiteralPath $ProgramDir) {
        Write-Host "  Deleting program folder $ProgramDir"
        Remove-Item -LiteralPath $ProgramDir -Recurse -Force
    }

    if ($PurgeData) {
        foreach ($dir in @($DataDir, $LocalDir)) {
            if (Test-Path -LiteralPath $dir) {
                Write-Host "  Deleting data folder $dir"
                Remove-Item -LiteralPath $dir -Recurse -Force
            }
        }
    }
    else {
        Write-Host "  Kept settings and logs:"
        Write-Host "    $DataDir"
        Write-Host "    $LocalDir"
        Write-Host "   (add -PurgeData to delete them too)"
    }
    Write-Host "Uninstall complete."
}

Assert-Elevated

if ($Uninstall) {
    Write-Host "$AppName uninstall"
    Uninstall-App
    exit 0
}

$from = Find-Source
Write-Host "$AppName install/update"
Write-Host "  Source: $from"

Install-ProgramFiles -From $from
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
New-Item -ItemType Directory -Force -Path $LocalDir | Out-Null
Sync-Autostart
Set-Shortcut (Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\$AppName.lnk")
Set-Shortcut (Join-Path $env:ProgramData "Microsoft\Windows\Start Menu\Programs\$AppName.lnk")
Set-FirewallRules
Register-UninstallEntry

if ($RestartExplorer) {
    Write-Host "  Restarting Explorer so the taskbar reads the new icon preference"
    Stop-Process -Name explorer -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
    if (-not (Get-Process explorer -ErrorAction SilentlyContinue)) { Start-Process explorer }
    Start-Sleep -Seconds 2
}

Write-Host ""
Write-Host "Done:"
Write-Host "  Program   $ExePath"
Write-Host "  Settings  $DataDir\settings.json (pyatv.conf with pairing credentials lives here too)"
Write-Host "  Logs      $LocalDir\logs\airrelay.log"
Write-Host "Run this script again to upgrade; settings and pairing credentials are kept."
