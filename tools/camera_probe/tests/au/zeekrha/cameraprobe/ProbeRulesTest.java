package au.zeekrha.cameraprobe;

public final class ProbeRulesTest {
    private static int checks;
    private static void check(boolean value) {
        checks++;
        if (!value) throw new AssertionError("Check " + checks);
    }
    public static void main(String[] args) {
        check(ProbeRules.strip(1280, 5140));
        check(!ProbeRules.strip(3840, 2160)); // Cabin cameras can advertise this too.
        check(!ProbeRules.usable(0, 5140));
        check(!ProbeRules.usable(Integer.MAX_VALUE, Integer.MAX_VALUE));
        check(!ProbeRules.usable(8192, 8192));
        check(ProbeRules.rank(1280, 5140) < ProbeRules.rank(1920, 1080));
        for (int[] source : new int[][]{{1280, 5140}, {5140, 1280}, {3840, 2160}, {640, 480}}) {
            int[] out = ProbeRules.bitmapSize(source[0], source[1]);
            check((long) out[0] * out[1] <= ProbeRules.BITMAP_PIXELS);
            check(out[0] <= source[0] && out[1] <= source[1]);
            check(Math.abs((double) out[0] / out[1] - (double) source[0] / source[1]) < 0.01);
        }
        for (int[] size : new int[][]{{1280, 5140}, {5141, 1280}}) {
            int total = 0, previous = 0;
            for (int i = 0; i < 4; i++) {
                int[] r = ProbeRules.quarter(size[0], size[1], i);
                boolean vertical = size[1] > size[0];
                check((vertical ? r[1] : r[0]) == previous);
                previous = vertical ? r[3] : r[2];
                total += (r[2] - r[0]) * (r[3] - r[1]);
            }
            check(total == size[0] * size[1]);
        }
        check(!ProbeRules.ready(0, 500, 123, 3));
        check(!ProbeRules.ready(2, 500, 123, 3));
        check(!ProbeRules.ready(3, 499, 123, 3));
        check(!ProbeRules.ready(3, 500, 0, 3));
        check(!ProbeRules.ready(3, 500, 123, 0));
        check(!ProbeRules.ready(3, 12000, 123, 3));
        check(ProbeRules.ready(3, 500, 123, 1));
        System.out.println("Passed " + checks + " probe limit / geometry / freshness checks");
    }
}
