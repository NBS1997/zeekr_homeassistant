param([string]$SdkRoot = "$env:LOCALAPPDATA\Android\Sdk")
$ErrorActionPreference = 'Stop'
# Isolated emulator state and a separate ADB server; never reuse the user's AVD.
$testRoot = Join-Path $PSScriptRoot 'build/emulator-test'
$env:ANDROID_AVD_HOME = Join-Path $testRoot 'avd'
$env:ANDROID_USER_HOME = Join-Path $testRoot 'android-user'
$env:ANDROID_SDK_ROOT = $SdkRoot
$env:ANDROID_ADB_SERVER_PORT = '5041'
$env:ADB_SERVER_SOCKET = 'tcp:localhost:5041'
$avd = Join-Path $env:ANDROID_AVD_HOME 'CameraProbeTest.avd'
New-Item -ItemType Directory -Path $testRoot, $avd, $env:ANDROID_USER_HOME -Force | Out-Null
$imageDir = Join-Path $SdkRoot 'system-images/android-36/google_apis_playstore/x86_64/'
if (!(Test-Path (Join-Path $imageDir 'system.img'))) { throw 'Required test image not installed' }
$config = @(
    'AvdId=CameraProbeTest', 'abi.type=x86_64', 'hw.cpu.arch=x86_64', 'hw.cpu.ncore=4',
    'hw.ramSize=2048', 'hw.lcd.width=1280', 'hw.lcd.height=800', 'hw.lcd.density=160',
    'hw.gpu.enabled=yes', 'hw.gpu.mode=swiftshader', 'hw.keyboard=yes', 'hw.mainKeys=no',
    'hw.camera.back=emulated', 'hw.camera.front=none', 'disk.dataPartition.size=2G',
    'showDeviceFrame=no', "image.sysdir.1=$imageDir", 'tag.id=google_apis_playstore',
    'tag.display=Google Play', 'PlayStore.enabled=true'
)
[IO.File]::WriteAllLines((Join-Path $avd 'config.ini'), $config)
[IO.File]::WriteAllLines((Join-Path $env:ANDROID_AVD_HOME 'CameraProbeTest.ini'), @('avd.ini.encoding=UTF-8', "path=$avd", 'target=android-36'))
$adb = Join-Path $SdkRoot 'platform-tools/adb.exe'
& $adb -P 5041 start-server
if ($LASTEXITCODE -ne 0) { throw 'Test ADB server failed to start' }
$emulator = Start-Process -FilePath (Join-Path $SdkRoot 'emulator/emulator.exe') -ArgumentList @(
    '-avd', 'CameraProbeTest', '-no-window', '-no-audio', '-no-snapshot', '-no-boot-anim',
    '-gpu', 'swiftshader', '-port', '5580', '-camera-back', 'emulated', '-camera-front', 'none'
) -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $testRoot 'stdout.log') -RedirectStandardError (Join-Path $testRoot 'stderr.log')
[IO.File]::WriteAllText((Join-Path $testRoot 'emulator.pid'), [string]$emulator.Id)
Write-Output "Started temporary headless emulator PID $($emulator.Id)"
$deadline = [DateTime]::UtcNow.AddSeconds(150)
while ([DateTime]::UtcNow -lt $deadline) {
    if ($emulator.HasExited) {
        Get-Content (Join-Path $testRoot 'stderr.log') -Tail 12
        Get-Content (Join-Path $testRoot 'stdout.log') -Tail 12
        throw 'Test emulator exited before boot'
    }
    $boot = & $adb -P 5041 -s emulator-5580 shell getprop sys.boot_completed 2>$null
    if ($boot -eq '1') { Write-Output 'Test emulator booted: emulator-5580 / ADB port 5041'; exit 0 }
    Start-Sleep -Seconds 2
}
throw 'Emulator boot timed out; inspect build/emulator-test logs'
