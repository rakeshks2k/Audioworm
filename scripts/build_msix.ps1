<#
.SYNOPSIS
    Packages dist\Audioworm into a Store-ready unsigned x64 MSIX for Microsoft Store submission.

.DESCRIPTION
    1. Generates multi-scale and unplated taskbar MSIX PNG visual assets from assets\logo.png.
    2. Stages dist\Audioworm\ + installer\msix\AppxManifest.xml into build\msix_stage\.
    3. Generates resources.pri via makepri.exe so Windows/Store picks exact DPI & unplated icons.
    4. Runs makeappx.exe pack (full strict validation, no /l) to produce
       installer\Output\Audioworm_<version>_x64.msix and writes a SHA-256 sidecar.

    Note: Microsoft Store automatically re-signs uploaded MSIX packages during certification.
#>
[CmdletBinding()]
param(
    [string]$Version = "1.0.0.0",
    [string]$MakeAppxPath = "",
    [string]$MakePriPath = "",
    [switch]$SkipPyInstallerCheck,
    [switch]$SkipPri
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

function Resolve-SdkTool {
    param(
        [string]$ExplicitPath,
        [string]$ToolName,
        [string]$FallbackDir = ""
    )
    if ($ExplicitPath -and (Test-Path -LiteralPath $ExplicitPath)) {
        return (Resolve-Path -LiteralPath $ExplicitPath).Path
    }
    if ($FallbackDir) {
        $cand = Join-Path $FallbackDir $ToolName
        if (Test-Path -LiteralPath $cand) {
            return (Resolve-Path -LiteralPath $cand).Path
        }
    }
    $cmd = Get-Command $ToolName -ErrorAction SilentlyContinue
    if ($cmd) {
        return $cmd.Source
    }
    $sdkHits = Get-ChildItem -Path "${env:ProgramFiles(x86)}\Windows Kits\10\bin" `
        -Filter $ToolName -Recurse -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -like "*\x64\*" } |
        Sort-Object FullName -Descending
    if ($sdkHits) {
        return $sdkHits[0].FullName
    }
    return ""
}

$RepoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $RepoRoot

try {
    $distDir = Join-Path $RepoRoot "dist\Audioworm"
    $exePath = Join-Path $distDir "Audioworm.exe"
    if (-not $SkipPyInstallerCheck -and -not (Test-Path -LiteralPath $exePath)) {
        throw "Missing PyInstaller build at $exePath. Run .\scripts\build_windows.ps1 -SkipInstaller first."
    }

    $manifestSrc = Join-Path $RepoRoot "installer\msix\AppxManifest.xml"
    if (-not (Test-Path -LiteralPath $manifestSrc)) {
        throw "Missing AppxManifest.xml at $manifestSrc"
    }

    $logoSrc = Join-Path $RepoRoot "assets\logo.png"
    if (-not (Test-Path -LiteralPath $logoSrc)) {
        throw "Missing logo source at $logoSrc"
    }

    $MakeAppxPath = Resolve-SdkTool -ExplicitPath $MakeAppxPath -ToolName "makeappx.exe"
    if (-not $MakeAppxPath) {
        throw "makeappx.exe not found. Pass -MakeAppxPath or install Windows SDK / Microsoft.Windows.SDK.BuildTools."
    }
    $sdkDir = Split-Path -Parent $MakeAppxPath
    Write-Host "Using makeappx.exe: $MakeAppxPath" -ForegroundColor Cyan

    if (-not $SkipPri) {
        $MakePriPath = Resolve-SdkTool -ExplicitPath $MakePriPath -ToolName "makepri.exe" -FallbackDir $sdkDir
        if (-not $MakePriPath) {
            throw "makepri.exe not found. Pass -MakePriPath or -SkipPri."
        }
        Write-Host "Using makepri.exe:  $MakePriPath" -ForegroundColor Cyan
    }

    # Validate manifest version format (must end in .0 for Microsoft Store)
    if ($Version -notmatch '^\d+\.\d+\.\d+\.0$') {
        throw "Store MSIX version must be four integers ending in .0 (got: $Version)"
    }

    # Clean staging directory
    $stageDir = Join-Path $RepoRoot "build\msix_stage"
    if (Test-Path -LiteralPath $stageDir) {
        Remove-Item -LiteralPath $stageDir -Recurse -Force
    }
    $assetsOut = Join-Path $stageDir "Assets"
    New-Item -ItemType Directory -Path $assetsOut -Force | Out-Null

    # Copy PyInstaller bundle via robocopy for speed on ~1.91 GiB tree
    Write-Host "Staging dist\Audioworm -> $stageDir ..." -ForegroundColor Cyan
    & robocopy.exe $distDir $stageDir /E /NFL /NDL /NJH /NJS /NC /NS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) {
        throw "robocopy failed with exit code $LASTEXITCODE"
    }

    # Copy manifest and sync Version attribute (UTF-8 without BOM matching XML declaration)
    [xml]$manifest = Get-Content -LiteralPath $manifestSrc -Raw -Encoding UTF8
    $manifest.Package.Identity.Version = $Version
    $manifestOut = Join-Path $stageDir "AppxManifest.xml"
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    $xw = New-Object System.Xml.XmlTextWriter($manifestOut, $utf8NoBom)
    try {
        $xw.Formatting = [System.Xml.Formatting]::Indented
        $manifest.Save($xw)
    } finally {
        $xw.Close()
    }

    # Generate multi-scale + unplated taskbar MSIX PNG assets from assets\logo.png
    $pythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
    if (-not (Test-Path -LiteralPath $pythonExe)) {
        throw "Python venv not found at $pythonExe"
    }
    Write-Host "Generating MSIX multi-scale & unplated PNG visual assets..." -ForegroundColor Cyan
    $pyScript = @'
import sys
from pathlib import Path
from PIL import Image

src = Path(sys.argv[1])
out = Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
BG = (18, 20, 19, 255)  # #121413

im = Image.open(src).convert("RGBA")

def save_fit(name, w, h, fill_ratio, bg=None):
    canvas = Image.new("RGBA", (w, h), bg if bg is not None else (0, 0, 0, 0))
    target = max(1, int(round(min(w, h) * fill_ratio)))
    icon = im.resize((target, target), Image.Resampling.LANCZOS)
    x = (w - target) // 2
    y = (h - target) // 2
    canvas.alpha_composite(icon, (x, y))
    canvas.save(out / name, "PNG", optimize=True)

count = 0
def emit(name, w, h, ratio, bg=None):
    global count
    save_fit(name, w, h, ratio, bg)
    count += 1

# Store & tile logos (base 100% + 200% scale)
for base, w, h, ratio, bg in [
    ("StoreLogo", 50, 50, 0.92, None),
    ("Square44x44Logo", 44, 44, 0.92, None),
    ("Square71x71Logo", 71, 71, 0.78, BG),
    ("Square150x150Logo", 150, 150, 0.72, BG),
    ("Square310x310Logo", 310, 310, 0.62, BG),
    ("Wide310x150Logo", 310, 150, 0.68, BG),
    ("SplashScreen", 620, 300, 0.56, BG),
]:
    emit(f"{base}.scale-100.png", w, h, ratio, bg)
    emit(f"{base}.scale-200.png", w * 2, h * 2, ratio, bg)

# Unplated taskbar / Start / Alt+Tab icons (transparent background)
for px in (16, 24, 32, 48, 256):
    emit(f"Square44x44Logo.targetsize-{px}_altform-unplated.png", px, px, 0.94, None)
    emit(f"Square44x44Logo.targetsize-{px}_altform-lightunplated.png", px, px, 0.94, None)

print(f"Generated {count} MSIX logo assets in {out}")
'@
    $pyScript | & $pythonExe - $logoSrc $assetsOut
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to generate MSIX PNG assets (exit code $LASTEXITCODE)"
    }

    # Generate resources.pri from an Assets-only root so _internal/ is never indexed into PRI
    if (-not $SkipPri) {
        $priRoot = Join-Path $RepoRoot "build\msix_pri_root"
        if (Test-Path -LiteralPath $priRoot) { Remove-Item -LiteralPath $priRoot -Recurse -Force }
        New-Item -ItemType Directory -Path (Join-Path $priRoot "Assets") -Force | Out-Null
        Copy-Item -LiteralPath $manifestOut -Destination (Join-Path $priRoot "AppxManifest.xml") -Force
        Copy-Item -Path (Join-Path $assetsOut "*") -Destination (Join-Path $priRoot "Assets") -Force

        $priConfig = Join-Path $RepoRoot "build\msix_priconfig.xml"
        $priOut = Join-Path $stageDir "resources.pri"
        if (Test-Path -LiteralPath $priConfig) { Remove-Item -LiteralPath $priConfig -Force }
        Write-Host "Generating resources.pri with makepri.exe (Assets only, single unsplit PRI)..." -ForegroundColor Cyan
        & $MakePriPath createconfig /cf $priConfig /dq en-US /pv 10.0.0 /o | Out-Null
        if ($LASTEXITCODE -ne 0) {
            throw "makepri createconfig failed with exit code $LASTEXITCODE"
        }
        # Strip <packaging> so all scales (100, 200) and unplated icons stay in ONE resources.pri
        [xml]$priXml = Get-Content -LiteralPath $priConfig -Raw -Encoding UTF8
        $pkgNode = $priXml.resources.packaging
        if ($pkgNode) {
            [void]$priXml.resources.RemoveChild($pkgNode)
        }
        $priXml.Save($priConfig)
        & $MakePriPath new /pr $priRoot /cf $priConfig /mn (Join-Path $priRoot "AppxManifest.xml") /of $priOut /in $manifest.Package.Identity.Name /o | Out-Null
        if ($LASTEXITCODE -ne 0) {
            throw "makepri new failed with exit code $LASTEXITCODE"
        }
        if (-not (Test-Path -LiteralPath $priOut)) {
            throw "Expected resources.pri was not created: $priOut"
        }
        Remove-Item -LiteralPath $priConfig -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $priRoot -Recurse -Force -ErrorAction SilentlyContinue
        $priSize = (Get-Item -LiteralPath $priOut).Length
        Write-Host "Generated: $priOut ($priSize bytes)" -ForegroundColor Green
    }

    # Ensure output directory exists and remove previous MSIX of same version
    $outputDir = Join-Path $RepoRoot "installer\Output"
    New-Item -ItemType Directory -Path $outputDir -Force | Out-Null
    $msixName = "Audioworm_${Version}_x64.msix"
    $msixOut = Join-Path $outputDir $msixName
    $shaOut = "$msixOut.sha256"
    if (Test-Path -LiteralPath $msixOut) { Remove-Item -LiteralPath $msixOut -Force }
    if (Test-Path -LiteralPath $shaOut) { Remove-Item -LiteralPath $shaOut -Force }

    # Pack MSIX strictly (no /l; Store signs it automatically; /o overwrites cleanly)
    Write-Host "Packing MSIX -> $msixOut ..." -ForegroundColor Cyan
    & $MakeAppxPath pack /d $stageDir /p $msixOut /o
    if ($LASTEXITCODE -ne 0) {
        throw "makeappx pack failed with exit code $LASTEXITCODE"
    }

    $hash = (Get-FileHash -LiteralPath $msixOut -Algorithm SHA256).Hash.ToLowerInvariant()
    [System.IO.File]::WriteAllText($shaOut, "$hash  $msixName`n", $utf8NoBom)

    $info = Get-Item -LiteralPath $msixOut
    Write-Host ("SUCCESS: {0} ({1:N2} GiB, {2} bytes)" -f $info.FullName, ($info.Length / 1GB), $info.Length) -ForegroundColor Green
    Write-Host "SHA-256: $hash" -ForegroundColor Green
} finally {
    Pop-Location
}
