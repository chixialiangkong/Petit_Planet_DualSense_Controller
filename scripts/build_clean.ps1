param(
    [switch]$NoAdmin
)

# 干净打包：打包期间用空壳顶替未完成的截屏菜单导航，成品不带 Pillow、体积约 9MB。
# 打包结束（成功或失败）都会用备份还原 gamepad/menu_navigation.py，源码不受影响。
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) { throw "Virtual environment not found: $Py" }

$Target = Join-Path $Root "gamepad\menu_navigation.py"
$Stub = Join-Path $Root "scripts\menu_navigation_stub.py"
$Backup = Join-Path $Root "gamepad\menu_navigation.py.clean-backup"

if (-not (Test-Path $Target)) { throw "menu_navigation.py not found: $Target" }
if (-not (Test-Path $Stub)) { throw "stub not found: $Stub" }
if (Test-Path $Backup) { throw "Backup already exists ($Backup) - previous build did not restore; aborting for safety" }

# 打包前确认 exe 未被占用（残留进程会锁住文件）
$ExePath = Join-Path $Root "dist\PetitPad.exe"
if (Test-Path $ExePath) {
    try { $fs = [System.IO.File]::Open($ExePath,'Open','ReadWrite','None'); $fs.Close() }
    catch { throw "dist\PetitPad.exe is locked: $($_.Exception.Message). Close running PetitPad first." }
}

Copy-Item -LiteralPath $Target -Destination $Backup -Force
try {
    Copy-Item -LiteralPath $Stub -Destination $Target -Force
    Write-Host "[PetitPad] menu_navigation replaced by stub for clean build"

    $pyiArgs = @(
        "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed",
        "--name", "PetitPad",
        "--icon", (Join-Path $Root "assets\petitpad.ico"),
        "--add-data", ((Join-Path $Root "ui\index.html") + ";ui"),
        "--distpath", (Join-Path $Root "dist"),
        "--workpath", (Join-Path $Root "build\pyinstaller"),
        "--specpath", (Join-Path $Root "build\pyinstaller")
    )
    if (-not $NoAdmin) { $pyiArgs += "--uac-admin" }
    $pyiArgs += (Join-Path $Root "petitpad_entry.py")

    & $Py @pyiArgs
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }

    if (-not (Test-Path $ExePath)) { throw "Expected output not found: $ExePath" }
    $Info = Get-Item $ExePath
    Write-Host ("[PetitPad] Built: {0} ({1:N2} MB)" -f $Info.FullName, ($Info.Length / 1MB))
}
finally {
    # 无论如何都还原源码，避免把半成品永久替换成空壳。
    if (Test-Path $Backup) {
        Copy-Item -LiteralPath $Backup -Destination $Target -Force
        Remove-Item -LiteralPath $Backup -Force
        Write-Host "[PetitPad] menu_navigation.py restored"
    }
}
