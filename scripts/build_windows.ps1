<#
.SYNOPSIS
    Repeatable Windows release build for Audioworm (PyInstaller bundle + Inno Setup installer + SHA-256).

.DESCRIPTION
    Industry-standard release script that prevents stale artifacts:
      1. Reads APP_NAME from app/ui/strings.py and builds cleanly without version suffixes.
      2. Always clears installer\Output\ before building so a skipped/failed step never leaves a stale installer.
      3. Verifies SHA-256 manifests (bin\checksums.json & models\checksums.json) before bundling.
      4. Runs PyInstaller (--clean --noconfirm audioworm.spec) unless -SkipPyInstaller is specified.
      5. Verifies critical bundle contents (and optionally Authenticode-signs binaries) before invoking Inno Setup 6 (ISCC.exe).
      6. Builds installer\Output\Audioworm.exe (optionally signed) and writes Audioworm.exe.sha256.
      7. Optionally mirrors dist\Audioworm to %LOCALAPPDATA%\Programs\Audioworm with -SyncLocal.
#>
[CmdletBinding()]
param(
    [switch]$SkipPyInstaller,
    [switch]$SkipInstaller,
    [switch]$SyncLocal,
    [string]$SignToolCommand = $env:AUDIOWORM_SIGN_CMD
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$RepoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $RepoRoot

try {
    # 1. Verify canonical app name (keep PE/Inno numeric field internal-only)
    $stringsPath = Join-Path $RepoRoot "app\ui\strings.py"
    $stringsContent = Get-Content -LiteralPath $stringsPath -Raw
    if ($stringsContent -notmatch 'APP_NAME\s*=\s*"([^"]+)"') {
        throw "Could not parse APP_NAME from $stringsPath"
    }
    $appName = $Matches[1]
    $appVersion = "1.0.0"
    Write-Host "Building $appName for Windows..." -ForegroundColor Cyan

    # 2. Always remove stale installer artifacts before building
    $outputDir = Join-Path $RepoRoot "installer\Output"
    if (Test-Path -LiteralPath $outputDir) {
        Write-Host "Clearing stale installer output: $outputDir"
        Get-ChildItem -LiteralPath $outputDir -Force | Remove-Item -Recurse -Force
    }

    # 2b. Verify bundled asset/worker SHA-256 manifests before packaging
    foreach ($manifestRel in @("bin\checksums.json", "models\checksums.json")) {
        $manifestPath = Join-Path $RepoRoot $manifestRel
        if (-not (Test-Path -LiteralPath $manifestPath)) {
            throw "Missing checksum manifest: $manifestPath"
        }
        $manifestDir = Split-Path -Parent $manifestPath
        $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
        foreach ($prop in $manifest.PSObject.Properties) {
            $relFile = $prop.Name -replace '/', '\'
            $targetFile = Join-Path $manifestDir $relFile
            if (-not (Test-Path -LiteralPath $targetFile)) {
                throw "Manifest verification failed - missing file: $targetFile"
            }
            $expectedHash = ([string]$prop.Value.sha256).ToLowerInvariant()
            $actualHash = (Get-FileHash -LiteralPath $targetFile -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($actualHash -ne $expectedHash) {
                throw "Manifest SHA-256 mismatch for $targetFile (expected=$expectedHash actual=$actualHash)"
            }
        }
        Write-Host "Verified SHA-256 manifest: $manifestRel" -ForegroundColor Green
    }

    # 3. Build PyInstaller one-folder bundle
    $distDir = Join-Path $RepoRoot "dist\Audioworm"
    if (-not $SkipPyInstaller) {
        $pythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $pythonExe)) {
            throw "Virtual environment Python not found: $pythonExe"
        }

        $buildDir = Join-Path $RepoRoot "build\audioworm"
        if (Test-Path -LiteralPath $buildDir) {
            Remove-Item -LiteralPath $buildDir -Recurse -Force
        }
        if (Test-Path -LiteralPath $distDir) {
            Remove-Item -LiteralPath $distDir -Recurse -Force
        }

        Write-Host "Running PyInstaller clean build..." -ForegroundColor Cyan
        & $pythonExe -m PyInstaller --clean --noconfirm (Join-Path $RepoRoot "audioworm.spec")
        if ($LASTEXITCODE -ne 0) {
            throw "PyInstaller build failed with exit code $LASTEXITCODE"
        }
    } else {
        Write-Host "Skipping PyInstaller build (-SkipPyInstaller); using existing $distDir" -ForegroundColor Yellow
    }

    # 4. Verify critical bundle files and bundled model/worker SHA-256 manifests
    $requiredPaths = @(
        (Join-Path $distDir "Audioworm.exe"),
        (Join-Path $distDir "_internal\bin\zonos3-worker.exe"),
        (Join-Path $distDir "_internal\bin\checksums.json"),
        (Join-Path $distDir "_internal\models\checksums.json"),
        (Join-Path $distDir "_internal\models\zonos3\backbone-ptq.gguf"),
        (Join-Path $distDir "_internal\models\zonos3\zac-keep2.gguf"),
        (Join-Path $distDir "_internal\models\zonos3\steer.gguf"),
        (Join-Path $distDir "_internal\models\nllb200\model.bin"),
        (Join-Path $distDir "_internal\models\nllb200\config.json"),
        (Join-Path $distDir "_internal\models\nllb200\shared_vocabulary.txt"),
        (Join-Path $distDir "_internal\models\nllb200\sentencepiece.bpe.model"),
        (Join-Path $distDir "_internal\ctranslate2"),
        (Join-Path $distDir "_internal\sentencepiece.libs"),
        (Join-Path $distDir "_internal\pypdfium2_raw"),
        (Join-Path $distDir "_internal\PySide6\plugins\multimedia\ffmpegmediaplugin.dll"),
        (Join-Path $distDir "_internal\assets"),
        (Join-Path $distDir "_internal\LICENSE"),
        (Join-Path $distDir "_internal\LICENSES"),
        (Join-Path $distDir "_internal\THIRD_PARTY_LICENSES.txt")
    )
    foreach ($req in $requiredPaths) {
        if (-not (Test-Path -LiteralPath $req)) {
            throw "Bundle verification failed - missing: $req"
        }
    }
    $internalDir = Join-Path $distDir "_internal"
    foreach ($pair in @(
        @{ Base = (Join-Path $internalDir "models"); Manifest = (Join-Path $internalDir "models\checksums.json") },
        @{ Base = (Join-Path $internalDir "bin"); Manifest = (Join-Path $internalDir "bin\checksums.json") }
    )) {
        $manifestObj = Get-Content -LiteralPath $pair.Manifest -Raw | ConvertFrom-Json
        foreach ($prop in $manifestObj.PSObject.Properties) {
            $targetFile = Join-Path $pair.Base ($prop.Name -replace '/', '\')
            if (-not (Test-Path -LiteralPath $targetFile)) {
                throw "Bundle manifest verification failed - missing: $targetFile"
            }
            $actualHash = (Get-FileHash -LiteralPath $targetFile -Algorithm SHA256).Hash.ToLower()
            if ($actualHash -ne $prop.Value.sha256.ToLower()) {
                throw "Bundle manifest SHA-256 mismatch for: $targetFile"
            }
        }
    }
    # 4b. Optional Authenticode code signing of all unsigned bundle binaries
    # Example AUDIOWORM_SIGN_CMD: 'signtool sign /fd sha256 /tr http://timestamp.digicert.com /td sha256 /sha1 <THUMBPRINT>'
    $useSignTool = -not [string]::IsNullOrWhiteSpace($SignToolCommand)
    if ($useSignTool) {
        Write-Host "Signing unsigned binaries in $distDir ..." -ForegroundColor Cyan
        $signTargets = Get-ChildItem -LiteralPath $distDir -Recurse -File | Where-Object {
            $_.Extension -in @(".exe", ".dll", ".pyd") -and (Get-AuthenticodeSignature -LiteralPath $_.FullName).Status -ne "Valid"
        }
        foreach ($file in $signTargets) {
            $cmdLine = "$SignToolCommand `"$($file.FullName)`""
            cmd /c $cmdLine
            if ($LASTEXITCODE -ne 0) {
                throw "Code signing failed for $($file.FullName) (exit=$LASTEXITCODE)"
            }
        }
        Write-Host "Signed $($signTargets.Count) bundle binaries." -ForegroundColor Green
    } else {
        Write-Host "WARNING: Building UNSIGNED binaries (set AUDIOWORM_SIGN_CMD or -SignToolCommand to enable Authenticode signing)." -ForegroundColor Yellow
    }

    $bundleExeHash = (Get-FileHash -LiteralPath (Join-Path $distDir "Audioworm.exe") -Algorithm SHA256).Hash
    Write-Host "Bundle Audioworm.exe SHA-256: $bundleExeHash" -ForegroundColor Green

    # 5. Build Inno Setup 6 installer and checksum sidecar
    if (-not $SkipInstaller) {
        $iscc = $null
        $cmdIscc = Get-Command "ISCC.exe" -ErrorAction SilentlyContinue
        if ($cmdIscc) {
            $iscc = $cmdIscc.Source
        } else {
            $candidates = @(
                (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
                "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
                "C:\Program Files\Inno Setup 6\ISCC.exe"
            )
            foreach ($cand in $candidates) {
                if (Test-Path -LiteralPath $cand) {
                    $iscc = $cand
                    break
                }
            }
        }
        if (-not $iscc) {
            throw "Inno Setup 6 (ISCC.exe) not found. Install it via: winget install --id JRSoftware.InnoSetup --source winget --scope user"
        }

        Write-Host "Building installer with: $iscc" -ForegroundColor Cyan
        $issPath = Join-Path $RepoRoot "installer\audioworm.iss"
        $isccArgs = @("/DMyAppVersion=$appVersion")
        if ($useSignTool) {
            $innoSignSpec = "audioworm_sign=$SignToolCommand `$f"
            $isccArgs += "/S$innoSignSpec"
            $isccArgs += "/DUseSignTool"
        }
        $isccArgs += $issPath
        & $iscc @isccArgs
        if ($LASTEXITCODE -ne 0) {
            throw "Inno Setup build failed with exit code $LASTEXITCODE"
        }

        $setupExe = Join-Path $outputDir "Audioworm.exe"
        if (-not (Test-Path -LiteralPath $setupExe)) {
            throw "Expected installer not found: $setupExe"
        }
        $sigStatus = (Get-AuthenticodeSignature -LiteralPath $setupExe).Status
        if ($useSignTool -and $sigStatus -ne "Valid") {
            throw "Installer signature verification failed: status=$sigStatus"
        }
        Write-Host "Installer Authenticode status: $sigStatus" -ForegroundColor $(if ($sigStatus -eq "Valid") { "Green" } else { "Yellow" })

        $setupHash = (Get-FileHash -LiteralPath $setupExe -Algorithm SHA256).Hash
        $shaFile = "$setupExe.sha256"
        "$setupHash  Audioworm.exe" | Set-Content -LiteralPath $shaFile -Encoding ascii
        $setupSizeMB = [math]::Round((Get-Item -LiteralPath $setupExe).Length / 1MB, 2)
        Write-Host "Built: $setupExe ($setupSizeMB MB)" -ForegroundColor Green
        Write-Host "SHA-256: $setupHash (written to $shaFile)" -ForegroundColor Green
    } else {
        Write-Host "Skipping installer build (-SkipInstaller). installer\Output\ has been cleared." -ForegroundColor Yellow
    }

    # 6. Optional local install sync (preserves Inno uninstaller files)
    if ($SyncLocal) {
        $installDir = [System.IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA "Programs\Audioworm"))
        if (-not $installDir.EndsWith("\Programs\Audioworm", [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "Refusing robocopy /MIR to unexpected install directory: $installDir"
        }
        if (-not (Test-Path -LiteralPath $installDir)) {
            New-Item -ItemType Directory -Path $installDir -Force | Out-Null
        }
        Write-Host "Syncing bundle to $installDir ..." -ForegroundColor Cyan
        & robocopy $distDir $installDir /MIR /XF unins000.exe unins000.dat /NFL /NDL /NP /NJH /NJS | Out-Null
        $rc = $LASTEXITCODE
        if ($rc -ge 8) {
            throw "robocopy failed with exit code $rc"
        }
        $installedHash = (Get-FileHash -LiteralPath (Join-Path $installDir "Audioworm.exe") -Algorithm SHA256).Hash
        if ($installedHash -ne $bundleExeHash) {
            throw "Local sync hash mismatch! dist=$bundleExeHash installed=$installedHash"
        }
        Write-Host "Synced local install matches bundle SHA-256." -ForegroundColor Green
    }
}
finally {
    Pop-Location
}
