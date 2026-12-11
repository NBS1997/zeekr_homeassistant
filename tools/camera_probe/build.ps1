param(
    [string]$SdkRoot = "$env:LOCALAPPDATA\Android\Sdk",
    [string]$BuildToolsVersion = '35.0.0',
    [string]$Platform = 'android-35'
)
$ErrorActionPreference = 'Stop'
$probeRoot = $PSScriptRoot
$build = Join-Path $probeRoot 'build'
$dist = Join-Path $probeRoot 'dist'
$buildTools = Join-Path $SdkRoot "build-tools\$BuildToolsVersion"
$androidJar = Join-Path $SdkRoot "platforms\$Platform\android.jar"
$javaBin = Split-Path (Get-Command javac.exe -ErrorAction Stop).Source
$java = Join-Path $javaBin 'java.exe'
$javac = Join-Path $javaBin 'javac.exe'
$jar = Join-Path $javaBin 'jar.exe'
$keytool = Join-Path $javaBin 'keytool.exe'
foreach ($required in @($androidJar, "$buildTools\aapt2.exe", "$buildTools\lib\d8.jar", "$buildTools\lib\apksigner.jar")) {
    if (!(Test-Path -LiteralPath $required)) { throw "Missing Android build tool: $required" }
}
function Run-Checked([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Build step failed: $Program (exit $LASTEXITCODE)" }
}
# Every run gets a new folder. No recursive deletion or stale compiled classes.
$run = Join-Path $build ([DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffffffZ'))
$classes = Join-Path $run 'classes'
$dex = Join-Path $run 'dex'
$testClasses = Join-Path $run 'test-classes'
New-Item -ItemType Directory -Path $classes, $dex, $testClasses, $dist -Force | Out-Null
$sources = @(Get-ChildItem -LiteralPath (Join-Path $probeRoot 'src') -Recurse -Filter '*.java' | ForEach-Object FullName)
$javacArgs = @('-encoding', 'UTF-8', '-source', '8', '-target', '8', '-Xlint:-options', '-classpath', $androidJar, '-d', $classes) + $sources
Run-Checked $javac $javacArgs
Run-Checked $javac @('-encoding', 'UTF-8', '-d', $testClasses,
    "$probeRoot\src\au\zeekrha\cameraprobe\ProbeRules.java",
    "$probeRoot\tests\au\zeekrha\cameraprobe\ProbeRulesTest.java")
Run-Checked $java @('-cp', $testClasses, 'au.zeekrha.cameraprobe.ProbeRulesTest')
$classesJar = Join-Path $run 'classes.jar'
Run-Checked $jar @('cf', $classesJar, '-C', $classes, '.')
Run-Checked $java @('-cp', "$buildTools\lib\d8.jar", 'com.android.tools.r8.D8', '--min-api', '26', '--lib', $androidJar, '--output', $dex, $classesJar)
$unsigned = Join-Path $run 'unsigned.apk'
Run-Checked "$buildTools\aapt2.exe" @('link', '-I', $androidJar, '--manifest', "$probeRoot\AndroidManifest.xml", '-o', $unsigned)
Add-Type -AssemblyName System.IO.Compression.FileSystem
$archive = [System.IO.Compression.ZipFile]::Open($unsigned, [System.IO.Compression.ZipArchiveMode]::Update)
try {
    [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, "$dex\classes.dex", 'classes.dex', [System.IO.Compression.CompressionLevel]::Optimal) | Out-Null
} finally { $archive.Dispose() }
$aligned = Join-Path $run 'aligned.apk'
Run-Checked "$buildTools\zipalign.exe" @('-f', '4', $unsigned, $aligned)
# Local debug signing identity only; password is the conventional non-secret Android debug password.
$keystore = Join-Path $build 'probe-debug.keystore'
if (!(Test-Path -LiteralPath $keystore)) {
    Run-Checked $keytool @('-genkeypair', '-keystore', $keystore, '-storepass', 'android', '-keypass', 'android',
        '-alias', 'androiddebugkey', '-keyalg', 'RSA', '-keysize', '2048', '-validity', '10000', '-dname', 'CN=7X Camera Probe Debug', '-noprompt')
}
$apk = Join-Path $dist '7x-camera-probe-0.1.apk'
Run-Checked $java @('-jar', "$buildTools\lib\apksigner.jar", 'sign', '--ks', $keystore, '--ks-key-alias', 'androiddebugkey',
    '--ks-pass', 'pass:android', '--key-pass', 'pass:android', '--out', $apk, $aligned)
Run-Checked $java @('-jar', "$buildTools\lib\apksigner.jar", 'verify', '--verbose', $apk)
Run-Checked "$buildTools\zipalign.exe" @('-c', '4', $apk)
Run-Checked "$buildTools\aapt2.exe" @('dump', 'permissions', $apk)
$hash = (Get-FileHash -LiteralPath $apk -Algorithm SHA256).Hash.ToLowerInvariant()
[System.IO.File]::WriteAllText("$apk.sha256", "$hash  7x-camera-probe-0.1.apk`n")
Write-Output "APK: $apk"
Write-Output "SHA256: $hash"
