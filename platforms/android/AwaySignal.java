package org.kivy.android;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/**
 * The signal of another device (myai/away_notices.py): „<kind>.<time>.<ids>.<check>“, kind 1 for notices and 0 for
 * „Probe senden“, an HMAC of each notice and of the whole; and the bounded reading of the server's answer. No Android
 * in here, so it is checked on the computer.
 */
final class AwaySignal {
    /** The same limit as for results that arrive with the device sync (phone_notices.FRESH). */
    static final long FRESH_SECONDS = 12L * 60 * 60;
    static final int MOST_BYTES = 256 * 1024, MOST_LINE = 8192;

    private AwaySignal() { }

    static boolean validChannel(String server, String topic, String key) {
        if (server == null || topic == null || key == null || server.length() > 200
                || !topic.matches("[A-Za-z0-9_-]{20,64}") || !key.matches("[0-9a-f]{64}")) return false;
        try {
            URI uri = new URI(server);
            String host = uri.getHost();
            if (host == null || uri.getUserInfo() != null || uri.getQuery() != null || uri.getFragment() != null) return false;
            if ("https".equals(uri.getScheme())) return true;
            return "http".equals(uri.getScheme()) && ("127.0.0.1".equals(host) || "localhost".equals(host));
        } catch (Exception invalid) { return false; }
    }

    private static String mac(String key, String text) throws Exception {
        byte[] secret = new byte[32];
        for (int i = 0; i < 32; i++) secret[i] = (byte) Integer.parseInt(key.substring(2 * i, 2 * i + 2), 16);
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(secret, "HmacSHA256"));
        StringBuilder out = new StringBuilder();
        for (byte b : mac.doFinal(text.getBytes(StandardCharsets.UTF_8))) out.append(String.format(java.util.Locale.ROOT, "%02x", b & 255));
        return out.toString();
    }

    /** The id a signal carries for one chat message. */
    static String id(String key, String source) throws Exception { return mac(key, "id:" + source).substring(0, 32); }

    static final class Signal {
        final boolean probe;
        final String[] ids;
        private Signal(boolean probe, String[] ids) { this.probe = probe; this.ids = ids; }
    }

    /**
     * A genuine and fresh signal, else null. Fresh by the sender's time or by the server's (when it took the message),
     * so a wrong clock on the computer does not silence the phone.
     */
    static Signal read(String key, String message, long nowMillis, long serverSeconds) {
        try {
            if (message == null || message.length() > 2400
                    || !message.matches("[01]\\.[0-9]{1,12}\\.[0-9a-f]{32}(,[0-9a-f]{32}){0,63}\\.[0-9a-f]{64}")) return null;
            int end = message.lastIndexOf('.');
            String body = message.substring(0, end);
            if (!MessageDigest.isEqual(mac(key, "sig:" + body).getBytes(StandardCharsets.US_ASCII),
                    message.substring(end + 1).getBytes(StandardCharsets.US_ASCII))) return null;
            String[] parts = body.split("\\.");
            if (!fresh(Long.parseLong(parts[1]), nowMillis) && !fresh(serverSeconds, nowMillis)) return null;
            return new Signal("0".equals(parts[0]), parts[2].split(","));
        } catch (Exception invalid) { return null; }
    }

    private static boolean fresh(long seconds, long nowMillis) {
        return Math.abs(nowMillis / 1000 - seconds) <= FRESH_SECONDS;
    }

    /**
     * The lines of the answer, at most MOST_BYTES and until the deadline (System.nanoTime). A line longer than
     * MOST_LINE is left out, the others count; what was read before a failure stays.
     */
    static ArrayList<String> lines(InputStream in, long deadline) {
        ArrayList<String> lines = new ArrayList<>();
        ByteArrayOutputStream line = new ByteArrayOutputStream();
        boolean tooLong = false;
        byte[] chunk = new byte[2048];
        int total = 0;
        try {
            int read;
            while (total < MOST_BYTES && System.nanoTime() < deadline && (read = in.read(chunk)) != -1) {
                total += read;
                for (int i = 0; i < read; i++) {
                    if (chunk[i] == '\n') {
                        if (!tooLong && line.size() > 0) lines.add(new String(line.toByteArray(), StandardCharsets.UTF_8));
                        line.reset();
                        tooLong = false;
                    } else if (line.size() < MOST_LINE) line.write(chunk[i]);
                    else tooLong = true;
                }
            }
            if (within(total, deadline) && !tooLong && line.size() > 0) lines.add(new String(line.toByteArray(), StandardCharsets.UTF_8));
        } catch (IOException cut) {
            // The complete lines so far count; the rest comes with the next look.
        }
        return lines;
    }

    /** The last line may stand without a newline, but not one cut off by a limit. */
    private static boolean within(int total, long deadline) {
        return total < MOST_BYTES && System.nanoTime() < deadline;
    }

    /** Inside the phone's quiet hours („HH:MM“, an end before the start lies on the next day)? */
    static boolean quiet(String start, String end, int minuteOfDay) {
        try {
            int from = minutes(start), to = minutes(end);
            return from < to ? minuteOfDay >= from && minuteOfDay < to : minuteOfDay >= from || minuteOfDay < to;
        } catch (Exception none) { return false; }
    }

    private static int minutes(String clock) {
        if (!clock.matches("[0-2][0-9]:[0-5][0-9]")) throw new IllegalArgumentException();
        return Integer.parseInt(clock.substring(0, 2)) * 60 + Integer.parseInt(clock.substring(3));
    }
}
