package au.zeekrha.cameraprobe;

/** Small, Android-independent limits and geometry for an experimental one-shot probe. */
public final class ProbeRules {
    public static final long TIMEOUT_MS = 12000;
    public static final long SETTLE_MS = 500;
    public static final int BITMAP_PIXELS = 4000000;
    private ProbeRules() {}

    public static boolean usable(int w, int h) {
        return w >= 16 && h >= 16 && w <= 8192 && h <= 8192 && (long) w * h <= 12000000;
    }

    public static boolean strip(int w, int h) {
        return usable(w, h) && (long) Math.max(w, h) >= 3L * Math.min(w, h);
    }

    /** Only a hint; never label a camera's direction from its ID. */
    public static int rank(int w, int h) {
        if (!usable(w, h)) return 100;
        if (w == 1280 && h == 5140) return 0;
        if (strip(w, h)) return 1;
        if ((long) w * h <= 1920 * 1080) return 2;
        return 3;
    }

    public static int[] bitmapSize(int w, int h) {
        if (!usable(w, h)) throw new IllegalArgumentException("Unsupported buffer size");
        double scale = Math.min(1.0, Math.sqrt((double) BITMAP_PIXELS / ((long) w * h)));
        return new int[]{Math.max(1, (int) (w * scale)), Math.max(1, (int) (h * scale))};
    }

    /** Full coverage without assuming vendor divider rows or labelling directions. */
    public static int[] quarter(int w, int h, int index) {
        if (!strip(w, h) || index < 0 || index > 3) throw new IllegalArgumentException("Not a four-part strip");
        if (h > w) return new int[]{0, h * index / 4, w, h * (index + 1) / 4};
        return new int[]{w * index / 4, 0, w * (index + 1) / 4, h};
    }

    /** Requires this run's new texture frames, not just a callback from opening a device. */
    public static boolean ready(int distinctFrames, long elapsedMs, long textureNs, int captureResults) {
        return distinctFrames >= 3 && elapsedMs >= SETTLE_MS && elapsedMs < TIMEOUT_MS
                && textureNs > 0 && captureResults > 0;
    }
}
