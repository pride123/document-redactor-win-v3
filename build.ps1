param([switch]$Offline)

$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    function Get-VerifiedFile($Url, $RelativePath, $Hash) {
        if (-not (Test-Path -LiteralPath $RelativePath)) {
            if ($Offline) { throw "Missing $RelativePath in the offline build cache." }
            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $RelativePath) | Out-Null
            Invoke-WebRequest -Uri $Url -OutFile $RelativePath
        }
        if ((Get-FileHash -LiteralPath $RelativePath).Hash -ne $Hash) {
            throw "SHA-256 mismatch for $RelativePath."
        }
    }

    if (-not (Test-Path -LiteralPath '.venv/Scripts/python.exe')) {
        py -3.12-64 -m venv .venv
        if ($LASTEXITCODE) { throw 'CPython 3.12 x64 is required.' }
    }
    $python = '.venv/Scripts/python.exe'
    $pipOptions = @()
    if ($Offline) { $pipOptions = @('--no-index', '--find-links', '.wheelhouse') }
    & $python -m pip --disable-pip-version-check install @pipOptions -r requirements-build.txt
    if ($LASTEXITCODE) { throw 'Dependency installation failed.' }

    $models = 'https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/923915d4ced2a7235221788285785a29c4a42d4a'
    Get-VerifiedFile "$models/rus.traineddata" 'assets/tessdata/rus.traineddata' 'E16E5E036CCE1D9EC2B00063CF8B54472625B9E14D893A169E2B0DEDEB4DF225'
    Get-VerifiedFile "$models/eng.traineddata" 'assets/tessdata/eng.traineddata' '7D4322BD2A7749724879683FC3912CB542F19906C83BCC1A52132556427170B2'
    Get-VerifiedFile 'https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main/LICENSE' 'assets/tessdata/LICENSE' 'CFC7749B96F63BD31C3C42B5C471BF756814053E847C10F3EB003417BC523D30'
    Get-VerifiedFile 'https://ftp.gnu.org/gnu/libiconv/libiconv-1.18.tar.gz' 'assets/notices/libiconv-1.18.tar.gz' '3B08F5F4F9B4EB82F151A7040BFD6FE6C6FB922EFE4B1659C66EA933276965E8'
    $iconvPkg = 'libiconv-1.18-hc1393d2_3'
    $cache = '.wheelhouse/libiconv'
    Get-VerifiedFile "https://conda.anaconda.org/conda-forge/win-64/$iconvPkg.conda" "$cache/$iconvPkg.conda" '35E04E3DDAC7720FC7C550A1C9F998604299D6A7BD1F3EC9B2825D825061DAA2'
    tar.exe -xf "$cache/$iconvPkg.conda" -C $cache
    if ($LASTEXITCODE) { throw 'Unable to open the libiconv package.' }
    tar.exe -xf "$cache/info-$iconvPkg.tar.zst" -C $cache
    if ($LASTEXITCODE) { throw 'Unable to extract the libiconv recipe.' }

    & $python -m PyInstaller --noconfirm DocRedactor.spec
    if ($LASTEXITCODE) { throw 'Windows executable build failed.' }
    & $python -X utf8 -m tools.package
    if ($LASTEXITCODE) { throw 'ZIP packaging failed.' }
}
finally {
    Pop-Location
}
