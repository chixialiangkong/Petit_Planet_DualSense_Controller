param(
    [string]$OutputDirectory
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
if (!$OutputDirectory) { $OutputDirectory = Join-Path $Root "dist" }
$OutputDirectory = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDirectory)

# 1. Locate Android SDK
$SdkCandidates = @(
    $env:ANDROID_SDK_ROOT,
    $env:ANDROID_HOME,
    (Join-Path $env:LOCALAPPDATA "Android\Sdk")
)
$Sdk = $SdkCandidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1

if (-not $Sdk) {
    throw "Android SDK not found. Set ANDROID_SDK_ROOT or install under %LOCALAPPDATA%\Android\Sdk."
}

$BuildToolsRoot = Join-Path $Sdk "build-tools"
$BtDirs = Get-ChildItem -Directory $BuildToolsRoot | Sort-Object Name -Descending
$StableBt = $BtDirs | Where-Object { $_.Name -notmatch "-rc" } | Select-Object -First 1
$BuildTools = if ($StableBt) { $StableBt.FullName } else { ($BtDirs | Select-Object -First 1).FullName }
if (-not $BuildTools) { throw "No Android build-tools found under $BuildToolsRoot" }

$PlatformsRoot = Join-Path $Sdk "platforms"
$PlatformDir = Get-ChildItem -Directory $PlatformsRoot |
    Where-Object { Test-Path (Join-Path $_.FullName "android.jar") } |
    Sort-Object Name -Descending | Select-Object -First 1
if (-not $PlatformDir) { throw "No android.jar found under $PlatformsRoot" }
$AndroidJar = Join-Path $PlatformDir.FullName "android.jar"

# 2. Locate JDK (javac / jar / keytool)
$JavacCmd = Get-Command javac -ErrorAction SilentlyContinue
if ($JavacCmd) {
    $JdkBin = Split-Path -Parent $JavacCmd.Source
} elseif ($env:JAVA_HOME -and (Test-Path (Join-Path $env:JAVA_HOME "bin\javac.exe"))) {
    $JdkBin = Join-Path $env:JAVA_HOME "bin"
} else {
    $JdkDir = Get-ChildItem -Directory "C:\Program Files\Microsoft\jdk-*", "C:\Program Files\Eclipse Adoptium\jdk-*", "C:\Program Files\Java\jdk-*" -ErrorAction SilentlyContinue |
        Sort-Object Name -Descending | Select-Object -First 1
    if (-not $JdkDir) { throw "JDK not found. Install JDK 17+ and ensure javac is on PATH." }
    $JdkBin = Join-Path $JdkDir.FullName "bin"
}

$Javac = Join-Path $JdkBin "javac.exe"
$JarExe = Join-Path $JdkBin "jar.exe"
$Keytool = Join-Path $JdkBin "keytool.exe"
$Aapt2 = Join-Path $BuildTools "aapt2.exe"
$D8 = Join-Path $BuildTools "d8.bat"
$Zipalign = Join-Path $BuildTools "zipalign.exe"
$Apksigner = Join-Path $BuildTools "apksigner.bat"

Write-Host "[PetitPad APK] SDK: $Sdk"
Write-Host "[PetitPad APK] Build-Tools: $BuildTools"
Write-Host "[PetitPad APK] Platform: $AndroidJar"
Write-Host "[PetitPad APK] JDK: $JdkBin"

# 3. Stage resources and the WebView UI outside the source tree.
$AndroidDir = Join-Path $Root "android"
$BuildDir = Join-Path $Root ("build\android\" + [guid]::NewGuid().ToString("N"))
$AssetsDir = Join-Path $BuildDir "assets"
$ResourcesDir = Join-Path $BuildDir "res"
New-Item -ItemType Directory -Force -Path $AssetsDir | Out-Null
Copy-Item -LiteralPath (Join-Path $AndroidDir "res") -Destination $ResourcesDir -Recurse
$UiFiles = @("index.html", "workbench.css", "workbench-api.js", "workbench.js")
foreach ($UiFile in $UiFiles) {
    Copy-Item -LiteralPath (Join-Path $Root "ui\$UiFile") -Destination $AssetsDir
}

$IconMap = @{
    "mipmap-mdpi"    = "icon-48.png"
    "mipmap-hdpi"    = "icon-72.png"
    "mipmap-xhdpi"   = "icon-96.png"
    "mipmap-xxhdpi"  = "icon-144.png"
    "mipmap-xxxhdpi" = "icon-192.png"
}
foreach ($kv in $IconMap.GetEnumerator()) {
    $destDir = Join-Path $ResourcesDir $kv.Key
    New-Item -ItemType Directory -Force -Path $destDir | Out-Null
    Copy-Item -Force (Join-Path $Root ("assets\" + $kv.Value)) (Join-Path $destDir "ic_launcher.png")
}

# 4. Prepare build directories
$GenDir = Join-Path $BuildDir "gen"
$ClassesDir = Join-Path $BuildDir "classes"
$DexDir = Join-Path $BuildDir "dex"
New-Item -ItemType Directory -Force -Path $GenDir, $ClassesDir, $DexDir | Out-Null

# 5. Compile & link Android resources with aapt2
$ResZip = Join-Path $BuildDir "res.zip"
$LinkedApk = Join-Path $BuildDir "linked.apk"
Write-Host "[PetitPad APK] Compiling resources..."
& $Aapt2 compile --dir $ResourcesDir -o $ResZip
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "[PetitPad APK] Linking resources & assets..."
& $Aapt2 link `
    -I $AndroidJar `
    --manifest (Join-Path $AndroidDir "AndroidManifest.xml") `
    -A $AssetsDir `
    --java $GenDir `
    -o $LinkedApk `
    $ResZip
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

# 6. Compile Java sources
$JavaFiles = @(
    @(Get-ChildItem -Recurse -Filter "*.java" (Join-Path $AndroidDir "src"))
    @(Get-ChildItem -Recurse -Filter "*.java" $GenDir)
) | ForEach-Object { $_.FullName }

Write-Host "[PetitPad APK] Compiling $($JavaFiles.Count) Java source files..."
& $Javac --release 11 -encoding UTF-8 -Xlint:-deprecation -cp $AndroidJar -d $ClassesDir @JavaFiles
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

# 7. Dex bytecode with d8
$ClassFiles = @(Get-ChildItem -Recurse -Filter "*.class" $ClassesDir | ForEach-Object { $_.FullName })
Write-Host "[PetitPad APK] Dexing $($ClassFiles.Count) class files..."
& $D8 --min-api 26 --lib $AndroidJar --output $DexDir @ClassFiles
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

# 8. Package classes.dex into APK (keep resources.arsc stored)
Write-Host "[PetitPad APK] Packaging classes.dex..."
& $JarExe uf0 $LinkedApk -C $DexDir classes.dex
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

# 9. Align APK
$AlignedApk = Join-Path $BuildDir "aligned.apk"
Write-Host "[PetitPad APK] Running zipalign..."
& $Zipalign -f -p 4 $LinkedApk $AlignedApk
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

# 10. Generate local signing keystore if needed
$Keystore = Join-Path $AndroidDir "petitpad.keystore"
if (-not (Test-Path $Keystore)) {
    Write-Host "[PetitPad APK] Generating signing keystore..."
    & $Keytool -genkeypair `
        -keystore $Keystore `
        -storetype PKCS12 `
        -alias petitpad `
        -keyalg RSA `
        -keysize 2048 `
        -validity 10000 `
        -storepass petitpad123 `
        -keypass petitpad123 `
        -dname "CN=PetitPad, OU=Gamepad, O=PetitPad, L=Shanghai, S=SH, C=CN"
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

# 11. Sign & verify APK
$SignedApk = Join-Path $BuildDir "PetitPad-android.apk"
Write-Host "[PetitPad APK] Signing APK..."
& $Apksigner sign `
    --ks $Keystore `
    --ks-key-alias petitpad `
    --ks-pass pass:petitpad123 `
    --key-pass pass:petitpad123 `
    --v4-signing-enabled false `
    --out $SignedApk `
    $AlignedApk
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "[PetitPad APK] Verifying alignment & signature..."
& $Zipalign -c -p 4 $SignedApk
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $Apksigner verify --verbose --print-certs $SignedApk
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null
$OutApk = Join-Path $OutputDirectory "PetitPad-android.apk"
Copy-Item -LiteralPath $SignedApk -Destination $OutApk -Force
$Info = Get-Item $OutApk
Write-Host ("[PetitPad APK] Built: {0} ({1:N2} KB)" -f $Info.FullName, ($Info.Length / 1KB))
