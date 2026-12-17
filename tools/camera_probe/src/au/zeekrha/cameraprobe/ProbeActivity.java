package au.zeekrha.cameraprobe;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Color;
import android.graphics.SurfaceTexture;
import android.graphics.Typeface;
import android.hardware.camera2.CameraManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.util.Size;
import android.view.Gravity;
import android.view.Surface;
import android.view.TextureView;
import android.view.View;
import android.view.ViewGroup;
import android.widget.AdapterView;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Spinner;
import android.widget.TextView;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.File;
import java.io.FileInputStream;
import java.io.OutputStream;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public final class ProbeActivity extends Activity {
    private static final int CAMERA_PERMISSION = 1, EXPORT = 2;
    private static final int CABIN = 0xff14181c, PANEL = 0xff20262b, INK = 0xfff2f5f7;
    private static final int MUTED = 0xffb0bac2, SIGNAL = 0xff8cdbca, AMBER = 0xffffca80;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService io = Executors.newSingleThreadExecutor();
    private CameraInventory inventory;
    private CameraManager manager;
    private TextView status, detail, frameLabel;
    private Button scan, capture, stop, export;
    private CheckBox parked;
    private Spinner cameras, sizes;
    private FrameLayout frame;
    private ImageView still;
    private Bitmap shown;
    private boolean foreground, busy, destroyed, exporting;
    private File latest, exportSource;
    private Run run;

    private static final class Run {
        CameraShot shot;
        TextureView texture;
        SurfaceTexture ownedTexture;
        boolean textureDestroyed, ended, surfaceStarted;
        long started, lastTextureNs;
        int frames;
        Bitmap image;
        JSONObject report;
        Runnable timeout, closeWatchdog;
        String outcome = "";
    }

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        manager = (CameraManager) getSystemService(CAMERA_SERVICE);
        getWindow().setStatusBarColor(CABIN);
        getWindow().setNavigationBarColor(CABIN);
        createScreen();
        latest = ReportStore.latest(getFilesDir());
        if (latest != null) {
            status.setText("Previous report available");
            detail.setText("Export the previous report, or scan cameras for a new test. Nothing is capturing.");
            showImage(latest);
        }
        updateControls();
    }

    private void createScreen() {
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true); scroll.setBackgroundColor(CABIN);
        LinearLayout page = column(); page.setPadding(dp(24), dp(20), dp(24), dp(24));
        scroll.addView(page);
        text(page, "7X / CAMERA PROBE", 14, SIGNAL).setLetterSpacing(0.12f);
        TextView title = text(page, "One frame. Four possible views.", 28, INK);
        title.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        text(page, "Parked test · capture on tap · v0.1", 14, MUTED);
        boolean wide = getResources().getConfiguration().screenWidthDp >= 760;
        LinearLayout body = new LinearLayout(this);
        body.setOrientation(wide ? LinearLayout.HORIZONTAL : LinearLayout.VERTICAL);
        LinearLayout.LayoutParams bodyParams = new LinearLayout.LayoutParams(-1, -2);
        bodyParams.topMargin = dp(20); page.addView(body, bodyParams);
        LinearLayout controls = column();
        body.addView(controls, new LinearLayout.LayoutParams(wide ? dp(328) : -1, -2));
        status = text(controls, "Ready to discover cameras", 22, INK);
        text(controls, "1  Discover", 14, MUTED);
        scan = button(controls, "Scan cameras", this::scanCameras, false);
        cameras = new Spinner(this);
        cameras.setContentDescription("Camera to test");
        controls.addView(cameras, new LinearLayout.LayoutParams(-1, dp(52)));
        setChoices(cameras, java.util.Collections.singletonList("Scan to see available cameras"));
        sizes = new Spinner(this); sizes.setContentDescription("Advertised output size");
        controls.addView(sizes, new LinearLayout.LayoutParams(-1, dp(52)));
        setChoices(sizes, java.util.Collections.singletonList("No output selected"));
        cameras.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            public void onItemSelected(AdapterView<?> a, View v, int position, long id) { selectCamera(); }
            public void onNothingSelected(AdapterView<?> a) {}
        });
        sizes.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            public void onItemSelected(AdapterView<?> a, View v, int p, long id) { updateControls(); }
            public void onNothingSelected(AdapterView<?> a) {}
        });
        text(controls, "2  Capture", 14, MUTED);
        parked = new CheckBox(this); parked.setText("I’m parked with the screen awake");
        parked.setTextColor(INK); parked.setTextSize(16); parked.setMinHeight(dp(52));
        parked.setButtonTintList(ColorStateList.valueOf(SIGNAL));
        controls.addView(parked); parked.setOnCheckedChangeListener((b, checked) -> updateControls());
        capture = button(controls, "Capture one frame", this::capture, true);
        stop = button(controls, "Stop capture", () -> end(run, "cancelled", "Stopped by you."), false);
        text(controls, "3  Bring back the result", 14, MUTED);
        export = button(controls, "Export report ZIP", this::exportReport, false);
        LinearLayout result = column();
        LinearLayout.LayoutParams resultParams = wide ? new LinearLayout.LayoutParams(0, -2, 1) : new LinearLayout.LayoutParams(-1, -2);
        if (wide) resultParams.leftMargin = dp(28); else resultParams.topMargin = dp(24);
        body.addView(result, resultParams);
        frameLabel = text(result, "CAPTURE PREVIEW", 13, MUTED);
        frame = new FrameLayout(this); frame.setBackgroundColor(PANEL);
        result.addView(frame, new LinearLayout.LayoutParams(-1, dp(wide ? 320 : 240)));
        still = new ImageView(this); still.setScaleType(ImageView.ScaleType.FIT_CENTER);
        still.setContentDescription("Captured camera image; view directions are unverified");
        frame.addView(still, new FrameLayout.LayoutParams(-1, -1));
        detail = text(result, "No camera opened. Scan first to see which feeds this head unit exposes.", 16, MUTED);
        text(result, "The export contains the image and device diagnostics. A surround candidate needs visual confirmation. Capture ends automatically after one frame or a 12-second timeout.", 14, MUTED);
        setContentView(scroll);
    }

    private LinearLayout column() { LinearLayout v = new LinearLayout(this); v.setOrientation(LinearLayout.VERTICAL); return v; }
    private int dp(int v) { return Math.round(v * getResources().getDisplayMetrics().density); }
    private TextView text(LinearLayout parent, String value, int size, int color) {
        TextView view = new TextView(this); view.setText(value); view.setTextSize(size); view.setTextColor(color);
        view.setPadding(0, dp(6), 0, dp(10)); parent.addView(view); return view;
    }
    private Button button(LinearLayout parent, String value, Runnable action, boolean primary) {
        Button b = new Button(this); b.setText(value); b.setAllCaps(false); b.setTextSize(16);
        b.setMinHeight(dp(56)); b.setTextColor(primary ? CABIN : INK);
        b.setBackgroundTintList(new ColorStateList(new int[][]{{android.R.attr.state_enabled}, {}}, new int[]{primary ? SIGNAL : PANEL, 0xff343b40}));
        b.setOnClickListener(v -> action.run());
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2); lp.bottomMargin = dp(4);
        parent.addView(b, lp); return b;
    }
    private void setChoices(Spinner spinner, List<String> labels) {
        ArrayAdapter<String> adapter = new ArrayAdapter<>(this, android.R.layout.simple_spinner_item, labels);
        adapter.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item); spinner.setAdapter(adapter);
    }
    private CameraInventory.Entry selected() {
        int index = cameras.getSelectedItemPosition() - 1;
        return inventory == null || index < 0 || index >= inventory.entries.size() ? null : inventory.entries.get(index);
    }
    private void selectCamera() {
        if (sizes == null) return;
        CameraInventory.Entry entry = selected();
        List<String> labels = new ArrayList<>();
        if (entry != null) for (Size size : entry.sizes) labels.add(size.toString());
        if (labels.isEmpty()) labels.add("No usable output sizes");
        setChoices(sizes, labels); updateControls();
    }
    private void updateControls() {
        if (export == null) return;
        boolean idle = !busy && run == null && !exporting;
        CameraInventory.Entry entry = selected();
        scan.setEnabled(idle); cameras.setEnabled(idle && inventory != null); sizes.setEnabled(idle && entry != null);
        parked.setEnabled(idle);
        capture.setEnabled(idle && foreground && parked.isChecked() && entry != null && !entry.sizes.isEmpty());
        stop.setEnabled(run != null && !run.ended);
        export.setEnabled(!busy && !exporting && latest != null && (run == null || run.ended));
    }

    private JSONObject report(String kind) {
        JSONObject o = new JSONObject();
        CameraInventory.put(o, "schemaVersion", 1); CameraInventory.put(o, "appVersion", "0.1");
        CameraInventory.put(o, "kind", kind); CameraInventory.put(o, "createdAtUtc", Instant.now().toString());
        CameraInventory.put(o, "sdk", Build.VERSION.SDK_INT); CameraInventory.put(o, "androidRelease", Build.VERSION.RELEASE);
        CameraInventory.put(o, "manufacturer", Build.MANUFACTURER); CameraInventory.put(o, "model", Build.MODEL);
        CameraInventory.put(o, "hardware", Build.HARDWARE); CameraInventory.put(o, "buildFingerprint", Build.FINGERPRINT);
        CameraInventory.put(o, "cameraPermission", checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED);
        CameraInventory.put(o, "cameraInventory", inventory == null ? new JSONArray() : inventory.cameras);
        CameraInventory.put(o, "inventoryError", inventory == null ? "Not scanned" : inventory.error);
        return o;
    }

    private void scanCameras() {
        if (busy || run != null) return;
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.CAMERA}, CAMERA_PERMISSION); return;
        }
        busy = true; clearImage(); status.setText("Discovering camera outputs…"); updateControls();
        io.execute(() -> {
            CameraInventory found = CameraInventory.scan(manager);
            main.post(() -> {
                if (destroyed) return;
                inventory = found;
                List<String> labels = new ArrayList<>(); labels.add("Choose a camera");
                int candidate = -1, candidateCount = 0;
                for (int i = 0; i < found.entries.size(); i++) {
                    CameraInventory.Entry e = found.entries.get(i); labels.add(e.toString());
                    if (e.strip && !e.sizes.isEmpty()) { candidate = i + 1; candidateCount++; }
                }
                setChoices(cameras, labels);
                if (candidateCount == 1) cameras.setSelection(candidate);
                else cameras.setSelection(0);
                String summary = found.entries.size() + " cameras found. " + (candidateCount == 1 ? "One surround candidate selected." : "Choose a camera explicitly; no unique surround candidate.");
                if (!found.error.isEmpty()) summary = found.error;
                detail.setText(summary + " Scanning did not open a camera.");
                JSONObject o = report("inventory"); CameraInventory.put(o, "outcome", found.error.isEmpty() ? "inventory_complete" : "inventory_failed");
                save(o, null, "Scan report saved");
            });
        });
    }

    @Override public void onRequestPermissionsResult(int request, String[] permissions, int[] grants) {
        super.onRequestPermissionsResult(request, permissions, grants);
        if (request != CAMERA_PERMISSION) return;
        if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) scanCameras();
        else {
            detail.setText("Camera permission was denied. On the car, also check Camera permission for App Lab. Export this report even if no camera is visible.");
            JSONObject o = report("inventory"); CameraInventory.put(o, "outcome", "permission_denied");
            busy = true; save(o, null, "Camera permission needed");
        }
    }

    private void capture() {
        CameraInventory.Entry entry = selected();
        if (!foreground || busy || run != null || !parked.isChecked() || entry == null || entry.sizes.isEmpty()) return;
        int index = sizes.getSelectedItemPosition();
        if (index < 0 || index >= entry.sizes.size()) return;
        Size size = entry.sizes.get(index);
        clearImage();
        Run r = new Run(); run = r; r.started = SystemClock.elapsedRealtime(); r.report = report("capture");
        CameraInventory.put(r.report, "cameraId", entry.id); CameraInventory.put(r.report, "requestedBuffer", size.toString());
        CameraInventory.put(r.report, "surroundCandidate", entry.strip); CameraInventory.put(r.report, "parkedAcknowledged", true);
        CameraInventory.put(r.report, "captureMethod", "New Camera2 preview session -> new TextureView -> bitmap, full frame scaled to <=4MP. No rotation, mirror correction or direction labels applied.");
        r.shot = new CameraShot(main, new CameraShot.Listener() {
            public void error(String message) { end(r, "camera_error", message); }
            public void released(boolean opened, boolean confirmed, String closeError) { ProbeActivity.this.released(r, opened, confirmed, closeError); }
        });
        r.texture = new TextureView(this);
        r.texture.setSurfaceTextureListener(new TextureView.SurfaceTextureListener() {
            public void onSurfaceTextureAvailable(SurfaceTexture texture, int w, int h) {
                r.ownedTexture = texture;
                if (r.ended || run != r) return;
                texture.setDefaultBufferSize(size.getWidth(), size.getHeight());
                r.surfaceStarted = true;
                r.shot.open(manager, entry.id, new Surface(texture));
            }
            public void onSurfaceTextureSizeChanged(SurfaceTexture texture, int w, int h) {}
            public boolean onSurfaceTextureDestroyed(SurfaceTexture texture) {
                r.textureDestroyed = true;
                if (!r.ended) end(r, "cancelled", "Preview surface closed.");
                // Retain until the camera confirms closure. released() owns the final release.
                return false;
            }
            public void onSurfaceTextureUpdated(SurfaceTexture texture) {
                if (r.ended || run != r || !foreground) return;
                long timestamp = texture.getTimestamp();
                if (timestamp > 0 && timestamp != r.lastTextureNs) { r.frames++; r.lastTextureNs = timestamp; }
                if (!ProbeRules.ready(r.frames, SystemClock.elapsedRealtime() - r.started, timestamp, r.shot.results.get())) return;
                // Post outside the rendering callback. A new TextureView per run prevents old-frame reuse.
                main.post(() -> copyFrame(r, size));
            }
        });
        float aspect = (float) size.getWidth() / size.getHeight();
        int boxW = Math.max(1, frame.getWidth()), boxH = Math.max(1, frame.getHeight());
        int w = Math.min(boxW, Math.max(1, Math.round(boxH * aspect)));
        int h = Math.min(boxH, Math.max(1, Math.round(w / aspect)));
        frame.addView(r.texture, new FrameLayout.LayoutParams(w, h, Gravity.CENTER));
        status.setText("Capturing one frame…"); frameLabel.setText("CAMERA OPENING · AUTO STOP IN 12 SECONDS");
        detail.setText("Camera " + entry.id + " · " + size + ". Waiting for fresh preview frames.");
        r.timeout = () -> end(r, "timeout", "No usable frame before the 12-second timeout.");
        main.postDelayed(r.timeout, ProbeRules.TIMEOUT_MS); updateControls();
    }

    private void copyFrame(Run r, Size size) {
        if (run != r || r.ended || !foreground) return;
        try {
            int[] out = ProbeRules.bitmapSize(size.getWidth(), size.getHeight());
            Bitmap b = r.texture.getBitmap(out[0], out[1]);
            if (b == null) { end(r, "copy_failed", "No texture image was available."); return; }
            JSONObject stats = ReportStore.statistics(b);
            if (stats.optInt("transparentSamples") == stats.optInt("sampleCount")) {
                b.recycle(); end(r, "copy_failed", "Texture copy returned an empty image."); return;
            }
            r.image = b;
            CameraInventory.put(r.report, "frameReceivedAtUtc", Instant.now().toString());
            CameraInventory.put(r.report, "textureTimestampNs", r.texture.getSurfaceTexture().getTimestamp());
            CameraInventory.put(r.report, "latestCaptureResultSensorTimestampNs", r.shot.sensorTimestampNs);
            CameraInventory.put(r.report, "timestampNote", "Texture timestamp and latest result are observations, not a matched image/result pair. Neither is a UTC timestamp.");
            end(r, "frame_received", "Frame received. Inspect the image to confirm its content.");
        } catch (RuntimeException | OutOfMemoryError e) { end(r, "copy_failed", "Could not copy frame: " + e); }
    }

    private void end(Run r, String outcome, String message) {
        if (r == null || run != r || r.ended) return;
        r.ended = true; r.outcome = outcome;
        main.removeCallbacks(r.timeout);
        CameraInventory.put(r.report, "outcome", outcome); CameraInventory.put(r.report, "message", message);
        CameraInventory.put(r.report, "textureFrames", r.frames); CameraInventory.put(r.report, "captureResults", r.shot.results.get());
        CameraInventory.put(r.report, "elapsedMsToStopRequest", SystemClock.elapsedRealtime() - r.started);
        CameraInventory.put(r.report, "closeRequestedAtUtc", Instant.now().toString());
        status.setText("Releasing camera…"); detail.setText(message); frameLabel.setText("STOP REQUESTED");
        r.shot.stop(); updateControls();
        r.closeWatchdog = () -> {
            if (run != r) return;
            // Keep capture disabled, but make a diagnostic export possible if the HAL never
            // acknowledges close. An eventual onOpened is still gated and immediately closed.
            CameraInventory.put(r.report, "cameraCloseConfirmed", false);
            CameraInventory.put(r.report, "closePending", true);
            try {
                JSONObject snapshot = new JSONObject(r.report.toString());
                detail.setText("Stop requested; the camera service has not confirmed release. You can export diagnostics. Reopen the app only after the camera service has recovered.");
                save(snapshot, null, "Camera release not confirmed");
            } catch (org.json.JSONException e) { detail.setText(e.toString()); }
        };
        main.postDelayed(r.closeWatchdog, 3000);
    }

    private void released(Run r, boolean opened, boolean confirmed, String closeError) {
        if (run != r) return;
        if (!r.ended) {
            r.ended = true; r.outcome = "camera_closed";
            CameraInventory.put(r.report, "outcome", r.outcome);
            main.removeCallbacks(r.timeout);
        }
        CameraInventory.put(r.report, "cameraOpened", opened);
        main.removeCallbacks(r.closeWatchdog);
        CameraInventory.put(r.report, "closePending", false);
        CameraInventory.put(r.report, "cameraCloseConfirmed", confirmed);
        CameraInventory.put(r.report, "closeError", closeError);
        CameraInventory.put(r.report, "releaseObservedAtUtc", Instant.now().toString());
        CameraInventory.put(r.report, "elapsedMsToRelease", SystemClock.elapsedRealtime() - r.started);
        frame.removeView(r.texture);
        if (r.ownedTexture != null) { r.ownedTexture.release(); r.ownedTexture = null; }
        run = null;
        frameLabel.setText("CAMERA RELEASED · SAVED IMAGE");
        save(r.report, r.image, "frame_received".equals(r.outcome) ? "Frame saved · camera released" : "Capture ended · report saved");
        r.image = null;
    }

    private void save(JSONObject report, Bitmap image, String message) {
        busy = true; latest = null; updateControls();
        io.execute(() -> {
            File file = null; String error = null;
            try { file = ReportStore.write(getFilesDir(), report, image); }
            catch (Exception | OutOfMemoryError e) { error = e.toString(); }
            finally { if (image != null) image.recycle(); }
            File saved = file; String failed = error;
            main.post(() -> {
                busy = false; latest = saved;
                if (destroyed) { if (run == null) io.shutdown(); return; }
                status.setText(failed == null ? message : "Report could not be saved");
                if (failed != null) detail.setText(failed);
                else { showImage(saved); detail.append("\nSaved locally. Export the ZIP, including unsuccessful tests."); }
                updateControls();
            });
        });
    }

    private void clearImage() {
        still.setImageDrawable(null);
        if (shown != null) { shown.recycle(); shown = null; }
        frameLabel.setText("CAPTURE PREVIEW");
    }
    private void showImage(File zip) {
        clearImage();
        File file = new File(zip.getParentFile(), "contact-sheet.jpg");
        boolean sheet = file.exists();
        if (!sheet) file = new File(zip.getParentFile(), "frame.jpg");
        if (!file.exists()) { frameLabel.setText("DIAGNOSTICS ONLY · NO IMAGE IN THIS REPORT"); return; }
        BitmapFactory.Options options = new BitmapFactory.Options(); options.inSampleSize = 2;
        shown = BitmapFactory.decodeFile(file.getAbsolutePath(), options); still.setImageBitmap(shown);
        frameLabel.setText(sheet ? "SAVED FRAME · FOUR SECTIONS, DIRECTIONS UNVERIFIED" : "SAVED FRAME · NOT A LIVE VIEW");
    }

    private void exportReport() {
        if (latest == null || busy || (run != null && !run.ended) || exporting) return;
        exportSource = latest; exporting = true; updateControls();
        Intent intent = new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("application/zip");
        intent.putExtra(Intent.EXTRA_TITLE, latest.getParentFile().getName() + ".zip");
        try { startActivityForResult(intent, EXPORT); }
        catch (android.content.ActivityNotFoundException e) {
            exporting = false; status.setText("No document picker available");
            detail.setText("Report is saved at files/reports/" + latest.getParentFile().getName() + "/report.zip. Use the ADB export instructions in the README."); updateControls();
        }
    }
    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request != EXPORT) return;
        if (result != RESULT_OK || data == null || data.getData() == null || exportSource == null) {
            exporting = false; updateControls(); return;
        }
        Uri destination = data.getData(); File source = exportSource;
        io.execute(() -> {
            String error = null;
            try (FileInputStream input = new FileInputStream(source); OutputStream output = getContentResolver().openOutputStream(destination, "wt")) {
                if (output == null) throw new java.io.IOException("Destination did not open");
                byte[] bytes = new byte[16384]; int n;
                while ((n = input.read(bytes)) != -1) output.write(bytes, 0, n);
                output.flush();
            } catch (Exception e) { error = e.toString(); }
            String failed = error;
            main.post(() -> {
                exporting = false;
                if (destroyed) return;
                status.setText(failed == null ? "Report exported" : "Export failed");
                if (failed != null) detail.setText(failed + " The local report is retained.");
                updateControls();
            });
        });
    }
    @Override protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        if (exporting && exportSource != null) state.putString("exportSource", exportSource.getAbsolutePath());
    }
    @Override protected void onRestoreInstanceState(Bundle state) {
        super.onRestoreInstanceState(state);
        String path = state.getString("exportSource");
        if (path != null && path.startsWith(new File(getFilesDir(), "reports").getAbsolutePath() + File.separator)) {
            exportSource = new File(path); exporting = true;
        }
        parked.setChecked(false); updateControls();
    }
    @Override protected void onResume() { super.onResume(); foreground = true; updateControls(); }
    @Override protected void onPause() {
        foreground = false;
        end(run, "cancelled", "Capture stopped when the app left the foreground.");
        super.onPause();
    }
    @Override protected void onDestroy() {
        destroyed = true; end(run, "cancelled", "Activity closed.");
        if (run == null) io.shutdown();
        clearImage(); super.onDestroy();
    }
}
