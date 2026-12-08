param(
    [switch]$NoAdmin
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) {
    throw "Virtual environment not found at $Py. Create it with: py -3.12 -m venv .venv"
}

if (-not (Test-Path (Join-Path $Root "assets\petitpad.ico"))) {
    & $Py (Join-Path $Root "scripts\make_icons.py")
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

$pyiArgs = @(
    "-m", "PyInstaller",
    "--noconfirm",
    "--clean",
    "--onefile",
    "--windowed",
    "--name", "PetitPad",
    "--icon", (Join-Path $Root "assets\petitpad.ico"),
    "--add-data", ((Join-Path $Root "ui\index.html") + ";ui"),
    "--distpath", (Join-Path $Root "dist"),
    "--workpath", (Join-Path $Root "build\pyinstaller"),
    "--specpath", (Join-Path $Root "build\pyinstaller")
)

if (-not $NoAdmin) {
    $pyiArgs += "--uac-admin"
}

$pyiArgs += (Join-Path $Root "petitpad_entry.py")

Write-Host "[PetitPad] Building Windows executable..."
& $Py @pyiArgs
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$ExePath = Join-Path $Root "dist\PetitPad.exe"
if (-not (Test-Path $ExePath)) {
    throw "Expected output not found: $ExePath"
}

$Info = Get-Item $ExePath
Write-Host ("[PetitPad] Built: {0} ({1:N2} MB)" -f $Info.FullName, ($Info.Length / 1MB))
