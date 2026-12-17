# 7X Camera Probe

An independent Android app to test camera access on an AU 7X. It
discovers Camera2 outputs, captures one frame on request, releases the camera,
and exports a ZIP. **It is not yet validated on the car.**

## Install and run

1. In Brave on the head unit, download
   [7x-camera-probe-0.1.apk](https://raw.githubusercontent.com/NBS1997/zeekr_homeassistant/camera-probe-v0.1/tools/camera_probe/downloads/7x-camera-probe-0.1.apk).
   Open the downloaded APK using the installation method supported by the head
   unit. Downloading successfully does not establish permission to install it.
   Developers of [Zeekr Shortcut](https://github.com/dts88/zeekr-shortcut-car)
   report that App Lab 1.0.0.26 blocks third-party sideloading. If installation
   is blocked, record the exact message and App Lab version before proceeding.
2. While parked with the screen awake, open **7X Camera Probe** and tap
   **Scan cameras**. Grant Camera permission. App Lab may also need Camera
   permission in the head unit's permission manager.
3. If exactly one camera advertises a long composite output, the app selects
   it as a **surround candidate**. Otherwise choose a camera manually. A camera
   ID or Android front/back lens label does not establish its vehicle direction.
   The size menu contains advertised preview outputs within resource limits.
4. Tick **I'm parked with the screen awake**, then tap **Capture one frame**.
   Wait for **Frame saved - camera released**, or the diagnostic error.
   Stop capture is available while waiting. Leaving the app requests a stop too.
5. Tap **Export report ZIP** and choose USB or another location offered by the
   Android document picker. Return the ZIP even if capture fails or no cameras
   are discovered. That result tells us what to try next.
6. Close the probe and check the factory camera display still works normally.

No account sign-in, region change or Home Assistant connection is needed.

## Output

Each scan/capture creates a separate report in app-private storage. The most
recent report can still be exported after reopening the app. Older reports are
retained for ADB retrieval. A failed attempt never inherits an old image.
Files remain until app data is cleared or the app is uninstalled.

- `report.json`: firmware/build, Android version, permission state, camera IDs,
  advertised SurfaceTexture/PRIVATE/JPEG/YUV sizes, lens/orientation metadata,
  selected buffer size, frame counters, timestamps, errors and camera closure.
- `frame.jpg`, after a successful frame copy: full preview frame, scaled
  proportionally to at most four megapixels. No direction, fisheye, mirroring
  or extra rotation correction is applied.
- `contact-sheet.jpg`, for a long strip: four equal sections arranged in a
  grid, labelled Section 1-4. Directions and vendor divider rows are unverified.
  Use `frame.jpg` as the reference.

The ZIP contains imagery and firmware information. The app does not collect
credentials, VIN, GPS, microphone audio or Android device serial numbers.

## Behavior and limits

- **CAMERA is the only manifest permission.** No network, background service,
  boot receiver, wake lock, remote command or automatic camera retry. The app
  does not change Sentry or vehicle settings.
- Scanning does not open cameras. Capture opens only the selected device.
  Each attempt gets a new TextureView and session.
- Capture requires three distinct positive texture timestamps, a successful
  Camera2 capture result and 500 ms of settling. This establishes newly
  delivered frames, not proof that the vehicle image producer has a current
  scene. Compare the image against the actual surroundings.
- After 12 seconds without a frame, closure is requested. Stop, leaving the
  foreground, surface loss, camera errors and success also request closure.
  Another capture is disabled until Camera2 reports `onClosed`.
- A stuck vendor camera service can delay open/close beyond the deadline.
  After three more seconds without confirmation, diagnostics can be exported,
  but new captures stay disabled. A late `onOpened` is immediately closed.
  Reports distinguish requested closure from confirmed closure.
- Uniform/black images are retained with statistics for diagnosis. Completely
  transparent texture copies are failures.
- Selectable outputs are at most 12 megapixels, with dimensions at most 8192.
  The camera can still reject an advertised size. Export the failure before
  trying another. The probe never cycles through cameras or sizes on its own.
- The layout adapts to screen width. Rotation recreates the activity and stops
  capture; completed reports remain on disk.

This app uses Android Camera2 directly. It does not embed 7xDash implementation,
manufacturer SDKs or relay URLs.

## Without a document picker

The app shows the saved report path. If ADB is available, list report folders:

```powershell
adb shell run-as au.zeekrha.cameraprobe ls files/reports
```

Retrieve a specific returned folder with binary-safe subprocess output:

```python
import pathlib, subprocess
folder = "probe-<actual folder from the listing>"
data = subprocess.check_output([
    "adb", "exec-out", "run-as", "au.zeekrha.cameraprobe",
    "cat", "files/reports/" + folder + "/report.zip",
])
pathlib.Path("7x-camera-report.zip").write_bytes(data)
```

If ADB is also unavailable, the on-screen camera/size list and error text are
still useful. This build deliberately has no upload service.

## Build

Uses installed JDK 17 and Android SDK tools without dependency downloads:

```powershell
.\build.ps1 -SdkRoot "$env:LOCALAPPDATA\Android\Sdk"
```

Build runs 35 assertions for image/memory limits, geometry and frame readiness,
compiles/dexes/packages the app, signs/verifies it, checks alignment and prints
manifest permissions. Fresh intermediate folders avoid stale class files.
The APK and SHA-256 are in `dist/`; artifacts and the debug key are git-ignored.
The `downloads/` directory contains the tested 0.1 APK snapshot and its checksum.

Requires Android 8+, targets Android 9 for older head units. Debug signing and
`debuggable=true` enable local ADB diagnostics. This is an experimental local
APK, not a Play Store release.

`test-emulator.ps1` starts an isolated headless emulator with synthetic camera,
workspace-local data and independent ADB on port 5041. It needs the installed
API 36 x86_64 image and Windows virtualization access. Emulator results cannot
establish compatibility with the 7X camera HAL.

## Verified on 11 December 2026

- APK built, signed, signature/alignment verified; only CAMERA requested.
- All 35 offline checks passed.
- Installed and ran on an isolated Android 16/API 36 x86_64 emulator.
- Denied Camera permission produced a saved diagnostic report. Granting it
  allowed scanning; the ordinary emulated camera was not auto-selected as a
  surround camera.
- Captured a 1280x720 synthetic image after six texture frames. The report
  recorded `cameraCloseConfirmed: true`, 530 ms to request closure and 701 ms
  to observe release.
- Exported through the Android document picker to Downloads. The returned ZIP
  passed integrity checks and contained `report.json` and `frame.jpg`.
- Leaving the foreground during another capture produced `outcome: cancelled`,
  confirmed camera closure in 194 ms and no image in that run.
- Restarting the app retained the latest report for export. Screenshots were
  inspected at 1280x800 and 480x960. No AndroidRuntime errors were observed in
  the capture check.

Local emulator evidence is under `build/emulator-test/` (git-ignored). Firmware
camera enumeration, composite-feed geometry, USB picker availability, factory
camera coexistence, actual vendor timeout behavior and car sleep/wake remain
unverified. No app was installed on the car by this task.
