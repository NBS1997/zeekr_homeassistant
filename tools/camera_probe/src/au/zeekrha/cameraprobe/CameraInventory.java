package au.zeekrha.cameraprobe;

import android.graphics.ImageFormat;
import android.graphics.SurfaceTexture;
import android.hardware.camera2.CameraCharacteristics;
import android.hardware.camera2.CameraManager;
import android.hardware.camera2.params.StreamConfigurationMap;
import android.util.Size;
import org.json.JSONArray;
import org.json.JSONObject;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;

final class CameraInventory {
    static final class Entry {
        final String id;
        final String lens;
        final List<Size> sizes = new ArrayList<>();
        boolean strip;
        Entry(String id, String lens) { this.id = id; this.lens = lens; }
        @Override public String toString() {
            return "Camera " + id + " · " + (strip ? "surround candidate" : lens);
        }
    }
    final List<Entry> entries = new ArrayList<>();
    final JSONArray cameras = new JSONArray();
    String error = "";

    static CameraInventory scan(CameraManager manager) {
        CameraInventory out = new CameraInventory();
        try {
            if (manager == null) throw new IllegalStateException("Camera service unavailable");
            for (String id : manager.getCameraIdList()) {
                JSONObject info = new JSONObject();
                put(info, "id", id);
                out.cameras.put(info);
                try {
                    CameraCharacteristics c = manager.getCameraCharacteristics(id);
                    Integer facing = c.get(CameraCharacteristics.LENS_FACING);
                    String lens = facing == null ? "unknown lens" : facing == 0 ? "front-facing" : facing == 1 ? "back-facing" : "external";
                    Entry entry = new Entry(id, lens);
                    put(info, "lensFacing", facing);
                    put(info, "sensorOrientation", c.get(CameraCharacteristics.SENSOR_ORIENTATION));
                    put(info, "hardwareLevel", c.get(CameraCharacteristics.INFO_SUPPORTED_HARDWARE_LEVEL));
                    put(info, "timestampSource", c.get(CameraCharacteristics.SENSOR_INFO_TIMESTAMP_SOURCE));
                    int[] caps = c.get(CameraCharacteristics.REQUEST_AVAILABLE_CAPABILITIES);
                    JSONArray capabilities = new JSONArray();
                    if (caps != null) for (int cap : caps) capabilities.put(cap);
                    put(info, "capabilities", capabilities);
                    StreamConfigurationMap map = c.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP);
                    LinkedHashSet<Size> choices = new LinkedHashSet<>();
                    if (map != null) {
                        try {
                            Size[] sizes = map.getOutputSizes(SurfaceTexture.class);
                            put(info, "surfaceTextureSizes", sizes(sizes));
                            if (sizes != null) java.util.Collections.addAll(choices, sizes);
                        } catch (RuntimeException e) { put(info, "surfaceTextureError", e.toString()); }
                        for (int format : new int[]{ImageFormat.PRIVATE, ImageFormat.JPEG, ImageFormat.YUV_420_888}) {
                            try {
                                Size[] sizes = map.getOutputSizes(format);
                                put(info, "format_" + format, sizes(sizes));
                                if (format == ImageFormat.PRIVATE && sizes != null) java.util.Collections.addAll(choices, sizes);
                            } catch (RuntimeException e) { put(info, "format_" + format + "_error", e.toString()); }
                        }
                    }
                    for (Size size : choices) {
                        if (ProbeRules.usable(size.getWidth(), size.getHeight())) {
                            entry.sizes.add(size);
                            entry.strip |= ProbeRules.strip(size.getWidth(), size.getHeight());
                        }
                    }
                    entry.sizes.sort((a, b) -> {
                        int rank = Integer.compare(ProbeRules.rank(a.getWidth(), a.getHeight()), ProbeRules.rank(b.getWidth(), b.getHeight()));
                        return rank != 0 ? rank : Long.compare((long) b.getWidth() * b.getHeight(), (long) a.getWidth() * a.getHeight());
                    });
                    put(info, "surroundCandidate", entry.strip);
                    put(info, "selectableSizes", sizes(entry.sizes.toArray(new Size[0])));
                    out.entries.add(entry);
                } catch (Exception e) { put(info, "error", e.toString()); }
            }
        } catch (Exception e) { out.error = e.toString(); }
        return out;
    }

    static JSONArray sizes(Size[] sizes) {
        JSONArray array = new JSONArray();
        if (sizes != null) for (Size s : sizes) array.put(s.toString());
        return array;
    }
    static void put(JSONObject o, String key, Object value) {
        try { o.put(key, value == null ? JSONObject.NULL : value); }
        catch (org.json.JSONException e) { throw new IllegalArgumentException(e); }
    }
}
