package au.zeekrha.cameraprobe;

import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.Rect;
import android.graphics.RectF;
import org.json.JSONObject;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.UUID;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;

/** Each run is immutable once published. Failed captures cannot export an earlier image as new. */
final class ReportStore {
    static File write(File files, JSONObject report, Bitmap image) throws Exception {
        File root = new File(files, "reports");
        if (!root.isDirectory() && !root.mkdirs()) throw new IOException("Cannot create report folder");
        File folder = new File(root, "probe-" + System.currentTimeMillis() + "-" + UUID.randomUUID().toString().substring(0, 8));
        if (!folder.mkdir()) throw new IOException("Cannot create run folder");
        if (image != null) {
            CameraInventory.put(report, "imageWidth", image.getWidth());
            CameraInventory.put(report, "imageHeight", image.getHeight());
            CameraInventory.put(report, "imageStatistics", statistics(image));
            jpeg(new File(folder, "frame.jpg"), image);
            if (ProbeRules.strip(image.getWidth(), image.getHeight())) {
                Bitmap sheet = contactSheet(image);
                try { jpeg(new File(folder, "contact-sheet.jpg"), sheet); }
                finally { sheet.recycle(); }
                CameraInventory.put(report, "contactSheet", "Four equal strip sections, in source order. Directions and divider rows are unverified; use frame.jpg as the reference.");
            }
        }
        try (FileOutputStream stream = new FileOutputStream(new File(folder, "report.json"))) {
            stream.write(report.toString(2).getBytes(StandardCharsets.UTF_8));
            stream.getFD().sync();
        }
        File temp = new File(folder, "report.zip.part");
        try (ZipOutputStream zip = new ZipOutputStream(new FileOutputStream(temp))) {
            for (String name : new String[]{"report.json", "frame.jpg", "contact-sheet.jpg"}) {
                File source = new File(folder, name);
                if (!source.isFile()) continue;
                zip.putNextEntry(new ZipEntry(name));
                try (FileInputStream input = new FileInputStream(source)) {
                    byte[] buffer = new byte[16384];
                    int n;
                    while ((n = input.read(buffer)) != -1) zip.write(buffer, 0, n);
                }
                zip.closeEntry();
            }
        }
        File result = new File(folder, "report.zip");
        if (!temp.renameTo(result)) throw new IOException("Cannot publish report ZIP");
        return result;
    }

    static File latest(File files) {
        File[] folders = new File(files, "reports").listFiles();
        File newest = null;
        if (folders != null) for (File folder : folders) {
            File zip = new File(folder, "report.zip");
            if (zip.isFile() && (newest == null || zip.lastModified() > newest.lastModified())) newest = zip;
        }
        return newest;
    }

    private static void jpeg(File target, Bitmap bitmap) throws IOException {
        try (FileOutputStream stream = new FileOutputStream(target)) {
            if (!bitmap.compress(Bitmap.CompressFormat.JPEG, 95, stream)) throw new IOException("JPEG encoding failed");
            stream.getFD().sync();
        }
    }

    static JSONObject statistics(Bitmap bitmap) {
        int min = 255, max = 0, transparent = 0, sampled = 0;
        long sum = 0;
        for (int y = 0; y < bitmap.getHeight(); y += Math.max(1, bitmap.getHeight() / 40)) {
            for (int x = 0; x < bitmap.getWidth(); x += Math.max(1, bitmap.getWidth() / 40)) {
                int c = bitmap.getPixel(x, y);
                int l = (Color.red(c) * 77 + Color.green(c) * 150 + Color.blue(c) * 29) >> 8;
                min = Math.min(min, l); max = Math.max(max, l); sum += l; sampled++;
                if (Color.alpha(c) == 0) transparent++;
            }
        }
        JSONObject o = new JSONObject();
        CameraInventory.put(o, "sampleCount", sampled);
        CameraInventory.put(o, "transparentSamples", transparent);
        CameraInventory.put(o, "luminanceMin", min);
        CameraInventory.put(o, "luminanceMax", max);
        CameraInventory.put(o, "luminanceMean", (double) sum / Math.max(1, sampled));
        CameraInventory.put(o, "nearlyUniform", max - min <= 2);
        CameraInventory.put(o, "interpretation", "Transport received a frame; this does not prove scene freshness or usable content. Black/uniform images are retained for diagnosis.");
        return o;
    }

    private static Bitmap contactSheet(Bitmap input) {
        Bitmap out = Bitmap.createBitmap(960, 1024, Bitmap.Config.ARGB_8888);
        Canvas canvas = new Canvas(out);
        canvas.drawColor(Color.rgb(18, 22, 26));
        Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG | Paint.FILTER_BITMAP_FLAG);
        for (int i = 0; i < 4; i++) {
            int[] r = ProbeRules.quarter(input.getWidth(), input.getHeight(), i);
            int left = (i % 2) * 480, top = (i / 2) * 512;
            float scale = Math.min(480f / (r[2] - r[0]), 480f / (r[3] - r[1]));
            float w = (r[2] - r[0]) * scale, h = (r[3] - r[1]) * scale;
            canvas.drawBitmap(input, new Rect(r[0], r[1], r[2], r[3]),
                    new RectF(left + (480 - w) / 2, top + (480 - h) / 2, left + (480 + w) / 2, top + (480 + h) / 2), paint);
            paint.setColor(Color.WHITE); paint.setTextSize(22);
            canvas.drawText("Section " + (i + 1) + " · direction unverified", left + 12, top + 504, paint);
        }
        return out;
    }
}
