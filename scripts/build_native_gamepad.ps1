param([switch]$IncludeUnsafeAutoInject)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot

Write-Host "[PetitPad] Building NoInject variant (safe)..."
& (Join-Path $PSScriptRoot "build_exe.ps1") -NativeVariant NoInject
if ($LASTEXITCODE -ne 0) { throw "NoInject build failed" }

if ($IncludeUnsafeAutoInject) {
    Write-Warning "AutoInject is unsafe on this build: it crashes PetitPlanet.exe in GameAssembly.dll (0xc0000005)."
    Write-Host "[PetitPad] Publishing self-contained native injection payload..."
    $InjectDir = Join-Path $Root "native-gamepad-prototype\GamepadInject"
    $Payload = Join-Path $InjectDir "publish-selfcontained"
    & dotnet publish (Join-Path $InjectDir "GamepadInject.csproj") -c Release -r win-x64 --self-contained true -o $Payload
    if ($LASTEXITCODE -ne 0) { throw "dotnet publish failed: $LASTEXITCODE" }
    $Hook = Join-Path $InjectDir "pp_hook.dll"
    if (!(Test-Path -LiteralPath $Hook)) { throw "Working hook DLL missing: $Hook" }
    Copy-Item -LiteralPath $Hook -Destination (Join-Path $Payload "pp_hook.dll") -Force
    $OldHook = Join-Path $Payload "petitpad_mode_hook.dll"
    if (Test-Path -LiteralPath $OldHook) { Remove-Item -LiteralPath $OldHook -Force }

    Write-Host "[PetitPad] Building UNSAFE AutoInject variant..."
    & (Join-Path $PSScriptRoot "build_exe.ps1") -NativeVariant AutoInject
    if ($LASTEXITCODE -ne 0) { throw "AutoInject build failed" }
}

Write-Host "[PetitPad] Done. Use PetitPad-NoInject.exe unless you explicitly accept the crash risk."
