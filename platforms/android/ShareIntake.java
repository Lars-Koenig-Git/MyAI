package org.kivy.android;

// Kamera 1: „Teilen → MyAI“. Another app shares photos, screenshots, PDFs or a text/link with MyAI.
// What it shares is foreign: it is read once, right away, while the one-time read grant holds (no lasting
// rights), only through content:// addresses (no file paths), checked by its first bytes (JPEG, PNG,
// WebP, GIF, PDF), at most ten files of 10 MB each, into MyAI's private cache. The sender's file name is
// shortened to a plain name without folders. MyAI then opens with a one-time token; its page fetches the
// files once (HostWebView) and puts them into a new chat. Nothing is sent without a tap on „Senden“.
// A token is random, known only inside this process and lives at most ten minutes; a new share replaces
// the one still waiting. Reading takes at most a minute; a stream that hangs is closed and dropped.
import android.app.Activity;
import android.content.ClipData;
import android.content.ContentResolver;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ProviderInfo;
import android.database.Cursor;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.provider.OpenableColumns;
import android.widget.Toast;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Iterator;
import java.util.List;
import java.util.Map;
import java.util.Set;

public final class ShareIntake extends Activity {
    static final String EXTRA = "myai.share";
    static final int MAX_FILES = 10;
    static final long MAX_BYTES = 10L * 1024 * 1024;
    static final int MAX_TEXT = 20000;
    static final long LIFETIME_MS = 10L * 60 * 1000;
    static final long READ_LIMIT_MS = 60L * 1000;
    private static final String FOLDER = "myai-shared";
    private static final String TOKEN = "[A-Za-z0-9_-]{43}";

    /** One shared file, kept in the private cache until the page fetched it. */
    static final class Item {
        final File file;
        final String name;
        final String type;
        boolean served;
        Item(File file, String name, String type) { this.file = file; this.name = name; this.type = type; }
    }

    /** What one share brought: files and text. */
    static final class Batch {
        final String token;
        final long created = System.currentTimeMillis();
        final List<Item> items = new ArrayList<>();
        String text = "";
        Batch(String token) { this.token = token; }
    }

    /** One reading in progress: its folder is reserved, and a hanging stream can be closed from outside. */
    static final class Reading {
        String token;
        boolean cancelled;
        private InputStream current;

        synchronized void hold(InputStream in) throws IOException {
            if (cancelled && in != null) {
                in.close();
                throw new IOException("too late");
            }
            current = in;
        }

        synchronized boolean cancelled() {
            return cancelled;
        }

        void cancel() {
            InputStream in;
            synchronized (this) {
                cancelled = true;
                in = current;
                current = null;
            }
            if (in != null) try { in.close(); } catch (IOException | RuntimeException ignored) {}
        }
    }

    private static final Map<String, Batch> pending = new HashMap<>();
    /** Folders being filled right now; the sweep leaves them alone. */
    private static final Set<String> reading = new HashSet<>();

    private static File folder(Context context) {
        return new File(context.getCacheDir(), FOLDER);
    }

    private static void deleteFolder(File dir) {
        File[] files = dir.listFiles();
        if (files != null) for (File file : files) file.delete();
        dir.delete();
    }

    /** Drops shares older than ten minutes, and any folder no share of this process knows. */
    static synchronized void sweep(Context context) {
        long now = System.currentTimeMillis();
        for (Iterator<Batch> it = pending.values().iterator(); it.hasNext();) {
            Batch batch = it.next();
            if (now - batch.created > LIFETIME_MS || now < batch.created) it.remove();
        }
        File[] dirs = folder(context).listFiles();
        if (dirs != null) for (File dir : dirs) {
            if (!pending.containsKey(dir.getName()) && !reading.contains(dir.getName())) deleteFolder(dir);
        }
    }

    /** Sign-out: nothing shared waits for the next person. */
    static synchronized void clear(Context context) {
        pending.clear();
        sweep(context);
    }

    static synchronized boolean known(String token) {
        return token != null && token.matches(TOKEN) && pending.containsKey(token);
    }

    /** The page's description of a share: names, types and text; files come one by one. */
    static synchronized org.json.JSONObject describe(String token) throws org.json.JSONException {
        Batch batch = token == null ? null : pending.get(token);
        if (batch == null) return null;
        org.json.JSONArray files = new org.json.JSONArray();
        for (Item item : batch.items) files.put(new org.json.JSONObject().put("name", item.name).put("type", item.type));
        return new org.json.JSONObject().put("token", token).put("files", files).put("text", batch.text);
    }

    /** One file of a share, handed out once; then it is deleted, and the share with its last file. */
    static synchronized byte[] take(Context context, String token, int index, String[] type) {
        sweep(context);
        Batch batch = token == null ? null : pending.get(token);
        if (batch == null || index < 0 || index >= batch.items.size()) return null;
        Item item = batch.items.get(index);
        if (item.served) return null;
        item.served = true;
        byte[] data = null;
        try (InputStream in = new java.io.FileInputStream(item.file)) {
            long size = item.file.length();
            if (size > 0 && size <= MAX_BYTES) {
                data = new byte[(int) size];
                int at = 0;
                while (at < data.length) {
                    int read = in.read(data, at, data.length - at);
                    if (read < 0) { data = null; break; }
                    at += read;
                }
            }
        } catch (IOException unreadable) {
            data = null;
        }
        item.file.delete();
        boolean done = true;
        for (Item other : batch.items) done &= other.served;
        if (done) {
            pending.remove(token);
            deleteFolder(new File(folder(context), token));
        }
        type[0] = item.type;
        return data;
    }

    private static synchronized void reserve(Reading read, String token) {
        read.token = token;
        reading.add(token);
    }

    /** A finished reading waits for the page; any older share still waiting goes (at most one waits). */
    private static boolean keep(Context context, Reading read, Batch batch) {
        synchronized (ShareIntake.class) {
            reading.remove(batch.token);
            if (read.cancelled()) {
                deleteFolder(new File(folder(context), batch.token));
                return false;
            }
            for (String older : new ArrayList<>(pending.keySet())) deleteFolder(new File(folder(context), older));
            pending.clear();
            pending.put(batch.token, batch);
            return true;
        }
    }

    /** Too slow or failed: the reading stops, its folder goes. */
    static void abandon(Context context, Reading read) {
        read.cancel();
        synchronized (ShareIntake.class) {
            if (read.token == null) return;
            reading.remove(read.token);
            pending.remove(read.token);  // finished just as time ran out: never delivered, so it goes too
            deleteFolder(new File(folder(context), read.token));
        }
    }

    // ------------------------------------------------------------------
    // Receiving

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        Intent intent = getIntent();
        // Reopened from the recent apps or restored, the share is old and its read grant gone.
        if (saved != null || intent == null || (intent.getFlags() & Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY) != 0
                || !(Intent.ACTION_SEND.equals(intent.getAction()) || Intent.ACTION_SEND_MULTIPLE.equals(intent.getAction()))) {
            finish();
            return;
        }
        List<Uri> streams = streams(intent);
        CharSequence shared = null;
        try { shared = intent.getCharSequenceExtra(Intent.EXTRA_TEXT); } catch (RuntimeException ignored) {}
        String text = shared == null ? "" : shared.toString().replace("\u0000", "").trim();
        if (text.length() > MAX_TEXT) text = text.substring(0, MAX_TEXT);
        final String sharedText = text;
        final ContentResolver resolver = getContentResolver();
        final Context app = getApplicationContext();
        final Handler main = new Handler(Looper.getMainLooper());
        final Reading read = new Reading();
        final boolean[] over = {false};  // touched on the main thread only
        // A sender whose stream hangs does not keep MyAI waiting: after a minute the reading stops.
        final Runnable tooSlow = () -> {
            if (over[0]) return;
            over[0] = true;
            abandon(app, read);
            Toast.makeText(app, "Das Teilen dauerte zu lange. Bitte noch einmal teilen.", Toast.LENGTH_LONG).show();
            finish();
        };
        main.postDelayed(tooSlow, READ_LIMIT_MS);
        // Read in the background (a large PDF takes a moment), while this activity holds the grant.
        new Thread(() -> {
            String[] problem = {null};
            Batch batch = receive(app, resolver, streams, sharedText, problem, read);
            main.post(() -> {
                if (over[0]) return;
                over[0] = true;
                main.removeCallbacks(tooSlow);
                if (batch != null) {
                    Context from = isDestroyed() ? app : this;
                    from.startActivity(new Intent(app, PythonActivity.class).putExtra(EXTRA, batch.token)
                            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP
                                    | Intent.FLAG_ACTIVITY_SINGLE_TOP));
                }
                if (problem[0] != null) Toast.makeText(app, problem[0], Toast.LENGTH_LONG).show();
                finish();
            });
        }, "MyAIShare").start();
    }

    private static List<Uri> streams(Intent intent) {
        List<Uri> found = new ArrayList<>();
        try {
            if (Intent.ACTION_SEND.equals(intent.getAction())) {
                Uri one = intent.getParcelableExtra(Intent.EXTRA_STREAM);
                if (one != null) found.add(one);
            } else {
                ArrayList<Uri> many = intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM);
                if (many != null) found.addAll(many);
            }
        } catch (RuntimeException broken) {
            // A sender's broken extras are ignored; the clip data below may still hold the files.
        }
        ClipData clip = intent.getClipData();
        if (found.isEmpty() && clip != null) {
            for (int i = 0; i < clip.getItemCount() && found.size() <= MAX_FILES; i++) {
                Uri uri = clip.getItemAt(i).getUri();
                if (uri != null) found.add(uri);
            }
        }
        return found;
    }

    static Batch receive(Context context, ContentResolver resolver, List<Uri> streams, String text, String[] problem,
            Reading read) {
        sweep(context);
        byte[] random = new byte[32];
        new SecureRandom().nextBytes(random);
        Batch batch = new Batch(android.util.Base64.encodeToString(random,
                android.util.Base64.URL_SAFE | android.util.Base64.NO_PADDING | android.util.Base64.NO_WRAP));
        batch.text = text;
        reserve(read, batch.token);  // before the folder exists, so no sweep takes it mid-copy
        long deadline = SystemClock.elapsedRealtime() + READ_LIMIT_MS;
        File dir = new File(folder(context), batch.token);
        int refused = 0;
        if (streams.size() > MAX_FILES) problem[0] = "MyAI nimmt höchstens " + MAX_FILES + " Dateien auf einmal.";
        for (Uri uri : streams) {
            if (batch.items.size() >= MAX_FILES) break;
            if (read.cancelled()) break;
            // Only addresses another app hands over for reading; never a file path or MyAI's own files.
            if (!foreign(context, uri)) { refused++; continue; }
            if (!dir.isDirectory() && !dir.mkdirs()) { refused++; continue; }
            File target = new File(dir, String.valueOf(batch.items.size()));
            String type = copy(resolver, uri, target, read, deadline);
            if (type == null) { target.delete(); refused++; continue; }
            batch.items.add(new Item(target, name(resolver, uri, type, batch.items.size() + 1), type));
        }
        if (refused > 0) problem[0] = "Nicht alles ließ sich übernehmen: MyAI nimmt Fotos, Bildschirmfotos, PDFs und Text bis 10 MB.";
        if (batch.items.isEmpty() && batch.text.isEmpty()) {
            abandon(context, read);
            if (problem[0] == null) problem[0] = "Hier war nichts dabei, das MyAI übernehmen kann.";
            return null;
        }
        return keep(context, read, batch) ? batch : null;
    }

    /**
     * A content:// address of another app. Android drops a "user@" part of the authority when it looks for
     * the provider, so such an address is refused outright, and the provider it reaches must not be MyAI's.
     */
    static boolean foreign(Context context, Uri uri) {
        if (uri == null || !"content".equals(uri.getScheme())) return false;
        String authority = uri.getAuthority();
        if (authority == null || authority.isEmpty() || authority.indexOf('@') >= 0 || uri.getUserInfo() != null) return false;
        String own = context.getPackageName();
        if (authority.equals(own) || authority.startsWith(own + ".")) return false;
        try {
            ProviderInfo provider = context.getPackageManager().resolveContentProvider(authority, 0);
            return provider == null || !own.equals(provider.packageName);
        } catch (RuntimeException unknown) {
            return false;
        }
    }

    /** Copies at most MAX_BYTES before the deadline; returns the type read from the first bytes, or null. */
    private static String copy(ContentResolver resolver, Uri uri, File target, Reading reading, long deadline) {
        InputStream in = null;
        try (OutputStream out = new FileOutputStream(target)) {
            in = resolver.openInputStream(uri);
            if (in == null) return null;
            reading.hold(in);
            byte[] buffer = new byte[64 * 1024];
            byte[] head = new byte[12];
            int headLength = 0;
            long total = 0;
            int read;
            while ((read = in.read(buffer)) > 0) {
                if (reading.cancelled() || SystemClock.elapsedRealtime() > deadline) return null;
                total += read;
                if (total > MAX_BYTES) return null;
                for (int i = 0; i < read && headLength < head.length; i++) head[headLength++] = buffer[i];
                out.write(buffer, 0, read);
            }
            return total == 0 ? null : sniff(head, headLength);
        } catch (IOException | RuntimeException unreadable) {
            return null;
        } finally {
            try { reading.hold(null); } catch (IOException ignored) {}
            if (in != null) try { in.close(); } catch (IOException | RuntimeException ignored) {}
        }
    }

    static String sniff(byte[] head, int length) {
        if (length >= 3 && (head[0] & 0xff) == 0xff && (head[1] & 0xff) == 0xd8 && (head[2] & 0xff) == 0xff) return "image/jpeg";
        if (length >= 8 && (head[0] & 0xff) == 0x89 && head[1] == 'P' && head[2] == 'N' && head[3] == 'G') return "image/png";
        if (length >= 6 && head[0] == 'G' && head[1] == 'I' && head[2] == 'F' && head[3] == '8') return "image/gif";
        if (length >= 12 && head[0] == 'R' && head[1] == 'I' && head[2] == 'F' && head[3] == 'F'
                && head[8] == 'W' && head[9] == 'E' && head[10] == 'B' && head[11] == 'P') return "image/webp";
        if (length >= 5 && head[0] == '%' && head[1] == 'P' && head[2] == 'D' && head[3] == 'F' && head[4] == '-') return "application/pdf";
        return null;
    }

    /**
     * A plain file name: the sender's last name part without folders, control characters or invisible
     * format characters (writing-direction overrides like U+202E would make "gpj.exe" look like "exe.jpg"),
     * with the right ending.
     */
    static String name(ContentResolver resolver, Uri uri, String type, int number) {
        String given = null;
        try (Cursor cursor = resolver.query(uri, new String[] {OpenableColumns.DISPLAY_NAME}, null, null, null)) {
            if (cursor != null && cursor.moveToFirst() && !cursor.isNull(0)) given = cursor.getString(0);
        } catch (RuntimeException ignored) {
            // No name then.
        }
        return plainName(given, type, number);
    }

    static String plainName(String given, String type, int number) {
        String ending = "application/pdf".equals(type) ? ".pdf" : "image/png".equals(type) ? ".png"
                : "image/gif".equals(type) ? ".gif" : "image/webp".equals(type) ? ".webp" : ".jpg";
        String base = given == null ? "" : given.replace('\\', '/');
        base = base.substring(base.lastIndexOf('/') + 1).replaceAll("[\\p{Cntrl}\\p{Cf}<>:\"|?*]", "").trim();
        int dot = base.lastIndexOf('.');
        if (dot > 0) base = base.substring(0, dot);
        base = base.replaceAll("^[.\\s]+", "");
        if (base.length() > 80) base = base.substring(0, 80).trim();
        if (base.isEmpty()) base = ("application/pdf".equals(type) ? "Geteiltes Dokument " : "Geteiltes Bild ") + number;
        return base + ending;
    }
}
