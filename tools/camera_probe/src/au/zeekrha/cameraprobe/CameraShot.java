package au.zeekrha.cameraprobe;

import android.hardware.camera2.CameraCaptureSession;
import android.hardware.camera2.CameraDevice;
import android.hardware.camera2.CameraManager;
import android.hardware.camera2.CaptureFailure;
import android.hardware.camera2.CaptureRequest;
import android.hardware.camera2.CaptureResult;
import android.hardware.camera2.TotalCaptureResult;
import android.os.Handler;
import android.os.HandlerThread;
import android.view.Surface;
import java.util.Collections;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;

/** One device, one preview surface, no retries. All Camera2 calls run off the UI thread. */
final class CameraShot {
    interface Listener {
        void error(String message);
        void released(boolean opened, boolean confirmed, String closeError);
    }
    final AtomicInteger results = new AtomicInteger();
    volatile long sensorTimestampNs;
    private final AtomicBoolean stopping = new AtomicBoolean();
    private final AtomicBoolean delivered = new AtomicBoolean();
    private final HandlerThread thread = new HandlerThread("camera-probe-shot");
    private final Handler work;
    private final Handler main;
    private final Listener listener;
    private CameraDevice device;
    private CameraCaptureSession session;
    private Surface surface;
    private boolean opening, opened, closeRequested;
    private String closeError = "";

    CameraShot(Handler main, Listener listener) {
        this.main = main; this.listener = listener;
        thread.start(); work = new Handler(thread.getLooper());
    }

    void open(CameraManager manager, String id, Surface target) {
        work.post(() -> {
            surface = target;
            if (stopping.get()) { release(false); return; }
            opening = true;
            try {
                manager.openCamera(id, new CameraDevice.StateCallback() {
                    @Override public void onOpened(CameraDevice d) {
                        opening = false; opened = true; device = d;
                        if (stopping.get()) { close(); return; }
                        configure(d);
                    }
                    @Override public void onDisconnected(CameraDevice d) {
                        opening = false; device = d;
                        fail("Camera disconnected or another app took it. No automatic retry.");
                    }
                    @Override public void onError(CameraDevice d, int error) {
                        opening = false; device = d;
                        fail("Camera open error " + error + " (1=in use, 2=limit, 3=disabled, 4=device, 5=service).");
                    }
                    @Override public void onClosed(CameraDevice d) {
                        if (!stopping.get()) fail("Camera closed before a frame was captured.");
                        device = null;
                        release(true);
                    }
                }, work);
            } catch (Exception e) {
                opening = false;
                fail("Open failed: " + e);
            }
        });
    }

    private void configure(CameraDevice d) {
        try {
            d.createCaptureSession(Collections.singletonList(surface), new CameraCaptureSession.StateCallback() {
                @Override public void onConfigured(CameraCaptureSession s) {
                    if (stopping.get()) { s.close(); return; }
                    session = s;
                    try {
                        CaptureRequest.Builder request = d.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW);
                        request.addTarget(surface);
                        // Keep the HAL's template defaults; no guessed AF, FPS, flash or vendor controls.
                        s.setRepeatingRequest(request.build(), new CameraCaptureSession.CaptureCallback() {
                            @Override public void onCaptureCompleted(CameraCaptureSession s, CaptureRequest q, TotalCaptureResult r) {
                                Long timestamp = r.get(CaptureResult.SENSOR_TIMESTAMP);
                                if (timestamp != null) sensorTimestampNs = timestamp;
                                results.incrementAndGet();
                            }
                            @Override public void onCaptureFailed(CameraCaptureSession s, CaptureRequest q, CaptureFailure f) {
                                if (!stopping.get()) fail("Capture request failed, reason " + f.getReason());
                            }
                        }, work);
                    } catch (Exception e) { fail("Preview request failed: " + e); }
                }
                @Override public void onConfigureFailed(CameraCaptureSession s) {
                    s.close();
                    if (!stopping.get()) fail("Camera rejected this output size. Export the report; another advertised size may work.");
                }
            }, work);
        } catch (Exception e) { fail("Session setup failed: " + e); }
    }

    void stop() {
        stopping.set(true); // Gate onOpened/onConfigured immediately, including an opening device.
        work.post(this::close);
    }

    private void fail(String error) {
        if (stopping.compareAndSet(false, true)) main.post(() -> listener.error(error));
        close();
    }

    private void close() {
        if (session != null) {
            try { session.close(); } catch (RuntimeException e) { closeError = e.toString(); }
            session = null;
        }
        if (device != null) {
            if (closeRequested) return;
            closeRequested = true;
            try { device.close(); }
            catch (RuntimeException e) {
                closeError = e.toString();
                // Remain stopped and await onClosed. Do not advertise a released camera or open another.
                main.post(() -> listener.error("Camera close was not confirmed: " + closeError));
            }
        } else if (!opening) {
            release(false);
        }
    }

    private void release(boolean confirmed) {
        if (!delivered.compareAndSet(false, true)) return;
        if (surface != null) { surface.release(); surface = null; }
        main.post(() -> listener.released(opened, confirmed, closeError));
        thread.quitSafely();
    }
}
