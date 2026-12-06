[CmdletBinding()]
param(
    # Copy the finished build into Program Files and refresh shortcuts, autostart
    # and firewall rules. Needs an elevated shell.
    [switch]$Install
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$root = [System.IO.Path]::GetFullPath($PSScriptRoot)
$python = Join-Path $root ".venv\Scripts\python.exe"
$src = Join-Path $root "src"
$packaging = Join-Path $root "packaging"
$spec = Join-Path $packaging "AirRelay.spec"
$distRoot = Join-Path $root "dist-complete"
$workRoot = Join-Path $root "build-complete"
$releaseRoot = Join-Path $root "release"
$builtApp = Join-Path $distRoot "AirRelay"

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Python environment not found: $python"
}

function Find-SignTool {
    $command = Get-Command signtool.exe -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    foreach ($root in @("${env:ProgramFiles(x86)}\Windows Kits\10\bin", "$env:ProgramFiles\Windows Kits\10\bin")) {
        if (-not (Test-Path -LiteralPath $root)) { continue }
        $found = Get-ChildItem -LiteralPath $root -Recurse -Filter "signtool.exe" -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -match '\\x64\\' } |
            Sort-Object FullName -Descending |
            Select-Object -First 1
        if ($found) { return $found.FullName }
    }
    return $null
}

foreach ($asset in @($spec, (Join-Path $packaging "airrelay.ico"))) {
    if (-not (Test-Path -LiteralPath $asset -PathType Leaf)) {
        throw "Missing build asset: $asset"
    }
}

$previousPythonPath = $env:PYTHONPATH
Push-Location $root
try {
    # The package lives in src/, so put it on sys.path for the tests and the spec.
    $env:PYTHONPATH = $src

    $version = (& $python -c "from airrelay import APP_VERSION; print(APP_VERSION)").Trim()
    if ($LASTEXITCODE -ne 0 -or -not $version) {
        throw "Could not read APP_VERSION"
    }

    & $python -m unittest discover -v
    if ($LASTEXITCODE -ne 0) {
        throw "Unit tests failed"
    }

    & $python -m ruff check $src (Join-Path $root "tests")
    if ($LASTEXITCODE -ne 0) {
        throw "Ruff checks failed"
    }

    & $python -m compileall -q $src
    if ($LASTEXITCODE -ne 0) {
        throw "Bytecode compilation failed"
    }

    & $python -m PyInstaller --noconfirm --clean --log-level WARN `
        --distpath $distRoot --workpath $workRoot $spec
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed"
    }

    $requiredRuntime = @(
        "_internal\_tcl_data",
        "_internal\_tk_data",
        "_internal\_tkinter.pyd",
        "_internal\tcl86t.dll",
        "_internal\tk86t.dll"
    )
    foreach ($relative in $requiredRuntime) {
        $requiredPath = Join-Path $builtApp $relative
        if (-not (Test-Path -LiteralPath $requiredPath)) {
            throw "Build is missing required Tk runtime: $relative"
        }
    }

    # Code signing. Without a certificate the build is still produced, but the
    # release is not distributable: SmartScreen blocks an unsigned download and
    # the installer's firewall rules make the warning worse.
    $signCert = $env:AIRRELAY_SIGN_CERT
    $signThumbprint = $env:AIRRELAY_SIGN_THUMBPRINT
    $builtExe = Join-Path $builtApp "AirRelay.exe"
    if ($signCert -or $signThumbprint) {
        $signtool = Find-SignTool
        if (-not $signtool) {
            throw "Signing is configured but signtool.exe was not found. Install the Windows SDK or unset AIRRELAY_SIGN_CERT/AIRRELAY_SIGN_THUMBPRINT."
        }
        $timestamp = "http://timestamp.digicert.com"
        if ($signThumbprint) {
            & $signtool sign /sha1 $signThumbprint /fd sha256 /tr $timestamp /td sha256 $builtExe
        }
        else {
            if (-not $env:AIRRELAY_SIGN_PASSWORD) {
                throw "AIRRELAY_SIGN_CERT is set but AIRRELAY_SIGN_PASSWORD is empty."
            }
            & $signtool sign /f $signCert /p $env:AIRRELAY_SIGN_PASSWORD /fd sha256 /tr $timestamp /td sha256 $builtExe
        }
        if ($LASTEXITCODE -ne 0) { throw "signtool failed (exit $LASTEXITCODE)" }
        & $signtool verify /pa $builtExe
        if ($LASTEXITCODE -ne 0) { throw "Signature verification failed" }
        Write-Host "  Signed: $builtExe"
    }
    else {
        Write-Warning "Unsigned build: set AIRRELAY_SIGN_CERT (+AIRRELAY_SIGN_PASSWORD) or AIRRELAY_SIGN_THUMBPRINT before shipping."
    }

    $stage = Join-Path $releaseRoot "AirRelay-$version-win64"
    $zip = Join-Path $releaseRoot "AirRelay-$version-win64.zip"
    $sum = "$zip.sha256"

    New-Item -ItemType Directory -Force -Path $releaseRoot | Out-Null
    foreach ($target in @($stage, $zip, $sum)) {
        $full = [System.IO.Path]::GetFullPath($target)
        $prefix = $releaseRoot.TrimEnd('\') + '\'
        if (-not $full.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "Refusing to replace a path outside release: $full"
        }
        if (Test-Path -LiteralPath $full) {
            Remove-Item -LiteralPath $full -Recurse -Force
        }
    }

    Copy-Item -LiteralPath $builtApp -Destination $stage -Recurse

    $privateFiles = Get-ChildItem -LiteralPath $stage -File | Where-Object {
        $_.Name -eq "settings.json" -or
        $_.Name -like "settings.json.*" -or
        $_.Name -eq "pyatv.conf" -or
        $_.Name -like "airrelay.log*"
    }
    foreach ($file in $privateFiles) {
        $full = [System.IO.Path]::GetFullPath($file.FullName)
        $prefix = [System.IO.Path]::GetFullPath($stage).TrimEnd('\') + '\'
        if (-not $full.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "Refusing to remove a file outside the release stage: $full"
        }
        Remove-Item -LiteralPath $full -Force
    }

    $logDir = Join-Path $stage "logs"
    if (Test-Path -LiteralPath $logDir) {
        Remove-Item -LiteralPath $logDir -Recurse -Force
    }

    Copy-Item -LiteralPath (Join-Path $root "README.md") -Destination $stage
    # Ship the installer so an extracted ZIP can install itself.
    Copy-Item -LiteralPath (Join-Path $root "install.ps1") -Destination $stage
    foreach ($document in @("LICENSE", "THIRD-PARTY-NOTICES.md")) {
        $source = Join-Path $root $document
        if (-not (Test-Path -LiteralPath $source -PathType Leaf)) {
            throw "Missing $document next to build_release.ps1"
        }
        Copy-Item -LiteralPath $source -Destination $stage
    }

    # Ship the license text of every bundled package, taken from the environment
    # that produced the build so it always matches the shipped version.
    $licenseDir = Join-Path $stage "licenses"
    New-Item -ItemType Directory -Force -Path $licenseDir | Out-Null
    $sitePackages = (& $python -c "import sysconfig; print(sysconfig.get_path('purelib'))").Trim()
    if ($LASTEXITCODE -ne 0 -or -not $sitePackages) {
        throw "Could not locate site-packages for the license bundle"
    }
    Get-ChildItem -LiteralPath $sitePackages -Directory -Filter "*.dist-info" | ForEach-Object {
        $name = $_.Name -replace '\.dist-info$', ''
        # Some wheels keep the text in a licenses/ subfolder (zeroconf, pyatv),
        # others as LICENSE/COPYING files next to METADATA.
        $files = @(Get-ChildItem -LiteralPath $_.FullName -File |
            Where-Object { $_.Name -match '^(LICEN[CS]E|COPYING|NOTICE)' })
        Get-ChildItem -LiteralPath $_.FullName -Directory |
            Where-Object { $_.Name -match '^(licen[cs]e|copying|notice)' } |
            ForEach-Object {
                $files += @(Get-ChildItem -LiteralPath $_.FullName -Recurse -File)
            }
        foreach ($file in $files) {
            Copy-Item -LiteralPath $file.FullName -Destination (Join-Path $licenseDir "$name-$($file.Name)")
        }
    }

    Compress-Archive -LiteralPath $stage -DestinationPath $zip -CompressionLevel Optimal
    $hash = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLowerInvariant()
    "$hash *AirRelay-$version-win64.zip" | Set-Content -LiteralPath $sum -Encoding ascii

    Write-Host ""
    Write-Host "Release folder: $stage"
    Write-Host "Release archive: $zip"
    Write-Host "SHA-256: $hash"

    # The installed app lives at a fixed path, so the firewall rule is written
    # once by install.ps1 instead of per versioned release folder. Nothing runs
    # from this stage directory, so a rule for it would only add confusion.

    if ($Install) {
        $installer = Join-Path $root "install.ps1"
        if (-not (Test-Path -LiteralPath $installer -PathType Leaf)) {
            throw "Missing installer: $installer"
        }
        # install.ps1 throws on failure, so a return here means it deployed.
        & $installer -Source $stage
    }
}
finally {
    Pop-Location
    if ($null -eq $previousPythonPath) {
        Remove-Item Env:\PYTHONPATH -ErrorAction SilentlyContinue
    }
    else {
        $env:PYTHONPATH = $previousPythonPath
    }
}
