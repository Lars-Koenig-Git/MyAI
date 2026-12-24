package org.kivy.android;

// N1 b: „Herunterladen“ in the app, for every button that has it (PDF, chat as PDF,
// document, export …). A WebView passes no download on, so the page leaves each finished file with
// MyAI (myai/android_downloads.py) and asks for /myai/android/download/<id>[.<id> …], a request
// HostWebView answers itself, shortly after a touch only (HostWebView.downloadRequest). This takes each
// file once from the local MyAI with the person's own cookie and puts it into „Downloads“ (Android 10
// and newer, no permission needed), under the name the PC would use. Android 8 and 9 ask where to
// save, one file after the other. When all files of one tap are there, one short message says where.
import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Intent;
import android.database.Cursor;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.provider.MediaStore;
import android.webkit.MimeTypeMap;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.Proxy;
import java.net.URL;
import java.net.URLDecoder;
import java.util.ArrayDeque;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import org.json.JSONArray;
import org.json.JSONObject;

final class AppDownloads {
    static final String PREFIX = "/myai/android/download/";
    static final String PATH = "/myai/android/download/[A-Za-z0-9_-]{43}(?:\\.[A-Za-z0-9_-]{43}){0,19}";
    static final int SAVE_REQUEST = 4110;
    static final long MAX_BYTES = 64L * 1024 * 1024 + 53; // includes the encrypted backup header
    private static final Pattern NAME = Pattern.compile("filename\\*=UTF-8''([A-Za-z0-9%._~!$&'()*+,;=:@-]{1,1800})");
    // What MyAI hands out or a mail or project may carry; never an app, a web page or a script that runs when opened.
    static final Set<String> ENDINGS = new HashSet<>(Arrays.asList(
            "pdf", "docx", "doc", "odt", "rtf", "xlsx", "xls", "ods", "pptx", "ppt", "odp",
            "txt", "md", "csv", "tsv", "json", "xml", "yml", "yaml", "toml", "ini", "css", "sql",
            "py", "ts", "java", "c", "cpp", "cs", "go", "rs", "rb", "php",
            "vcf", "ics", "ris", "bib", "eml", "myai",
            "png", "jpg", "jpeg", "gif", "webp", "heic", "heif", "bmp", "tif", "tiff",
            "mp3", "m4a", "wav", "ogg", "opus", "mp4", "mov", "webm", "zip"));
    // Ablage F: „Alle Dateien speichern“ – every file of the person, with the folders of the PC's MyAI-Ordner,
    // into Documents/MyAI (Android 10 and newer, no permission); a second tap writes over MyAI's own copies.
    static final String ALL_PREFIX = "/myai/android/save-all/";
    static final String ALL_PATH = "/myai/android/save-all/[A-Za-z0-9_-]{43}";
    static final String ALL_FOLDER = "MyAI";
    static final int ALL_FILES = 20000;
    static final int LIST_BYTES = 8 * 1024 * 1024;
    static final int FOLDER_DEPTH = 8;
    static final String ALL_TOO_OLD = "Alle Dateien speichern geht ab Android 10. Einzelne Dateien lassen sich weiter herunterladen.";
    static final String ALL_BUSY = "MyAI speichert gerade alle Dateien. Bitte warten, bis es fertig ist.";
    static final String ONE_AT_A_TIME = "Mit Android 8 und 9 geht nur eine Datei auf einmal. Bitte die nächste danach herunterladen.";

    interface Host {
        int port();
        int generation();
        boolean valid(String cookie, int generation);
        void message(String text);
    }

    private static final class Held {
        final String name, type;
        final byte[] data;
        final String cookie;
        final int generation;
        Held(String name, String type, byte[] data, String cookie, int generation) {
            this.name = name; this.type = type; this.data = data; this.cookie = cookie; this.generation = generation;
        }
    }

    private final Activity activity;
    private final Host host;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    // UI thread only: files of the current taps not yet done, and what came of them.
    private int waiting;
    private final ArrayList<String> saved = new ArrayList<>();
    private boolean failed;
    private boolean chosen;
    private final ArrayList<String> notes = new ArrayList<>();
    // Android 8 and 9: at most one file waits in memory for „Speichern unter“; more are refused with a note.
    private final ArrayDeque<Held> toChoose = new ArrayDeque<>();
    private Held choosing;
    private final AtomicBoolean holding = new AtomicBoolean();
    private boolean savingAll; // UI thread only

    AppDownloads(Activity activity, Host host) {
        this.activity = activity;
        this.host = host;
    }

    /** UI thread: path matched PATH, the page is MyAI's own and in front. */
    void start(String path, String cookie) {
        int generation = host.generation();
        for (String id : path.substring(PREFIX.length()).split("\\.")) {
            waiting++;
            worker.execute(() -> take(id, cookie, generation));
        }
    }

    /** UI thread: path matched ALL_PATH, the page is MyAI's own and in front, shortly after a touch. */
    void startAll(String path, String cookie) {
        if (Build.VERSION.SDK_INT < 29) { host.message(ALL_TOO_OLD); return; }
        if (savingAll) { host.message(ALL_BUSY); return; }
        savingAll = true;
        int generation = host.generation();
        String key = path.substring(ALL_PREFIX.length());
        worker.execute(() -> takeAll(key, cookie, generation));
    }

    void close() {
        worker.shutdownNow();
        toChoose.clear();
        choosing = null;
        holding.set(false);
    }

    private HttpURLConnection open(String id, String cookie) throws Exception {
        HttpURLConnection c = (HttpURLConnection) new URL("http://127.0.0.1:" + host.port()
                + "/api/myai/assistant/downloads/" + id).openConnection(Proxy.NO_PROXY);
        c.setInstanceFollowRedirects(false);
        c.setConnectTimeout(10000); c.setReadTimeout(30000);
        c.setRequestProperty("Cookie", cookie);
        c.setRequestProperty("Accept-Encoding", "identity");
        return c;
    }

    /** The name MyAI gave the file; never a path. */
    static String name(String disposition) {
        if (disposition == null) return null;
        Matcher found = NAME.matcher(disposition);
        if (!found.find()) return null;
        try {
            String name = URLDecoder.decode(found.group(1).replace("+", "%2B"), "UTF-8");
            // Counted in characters as MyAI counts them (android_downloads.py); Android takes 255 bytes.
            if (name.isEmpty() || name.codePointCount(0, name.length()) > 150
                    || name.getBytes(StandardCharsets.UTF_8).length > 255 || name.contains("/") || name.contains("\\")
                    || name.startsWith(".") || !name.equals(name.trim())) return null;
            for (int i = 0; i < name.length(); i++) if (Character.isISOControl(name.charAt(i))) return null;
            return name;
        } catch (Exception e) { return null; }
    }

    /** One part of a path MyAI hands over (a folder or a file name): the rule of name(), never „..“ or a path. */
    static boolean part(String text) {
        if (text == null || text.isEmpty() || text.codePointCount(0, text.length()) > 150
                || text.getBytes(StandardCharsets.UTF_8).length > 255 || text.contains("/") || text.contains("\\")
                || text.startsWith(".") || !text.equals(text.trim())) return false;
        for (int i = 0; i < text.length(); i++) if (Character.isISOControl(text.charAt(i))) return false;
        return true;
    }

    /** Where a file of „Alle Dateien speichern“ goes: Documents/MyAI/<folders>/, or null. */
    static String relative(JSONArray folder) {
        if (folder == null || folder.length() > FOLDER_DEPTH) return null;
        StringBuilder path = new StringBuilder(Environment.DIRECTORY_DOCUMENTS).append('/').append(ALL_FOLDER).append('/');
        for (int i = 0; i < folder.length(); i++) {
            String one = folder.optString(i, null);
            if (!part(one)) return null;
            path.append(one).append('/');
        }
        return path.toString();
    }

    /** What „Alle Dateien speichern“ files: what „Herunterladen“ allows, and a document's cleaned page. */
    static boolean allowedInAll(String name) {
        return allowedEnding(name) || name.toLowerCase(Locale.ROOT).endsWith(".html");
    }

    static boolean allowedEnding(String name) {
        int dot = name.lastIndexOf('.');
        return dot > 0 && ENDINGS.contains(name.substring(dot + 1).toLowerCase(Locale.ROOT));
    }

    /** The type from the ending, so Android keeps the name as it is (no „.txt“ added to „.md“). */
    static String type(String name) {
        int dot = name.lastIndexOf('.');
        String known = dot < 0 ? null : MimeTypeMap.getSingleton()
                .getMimeTypeFromExtension(name.substring(dot + 1).toLowerCase(Locale.ROOT));
        return known != null ? known : "application/octet-stream";
    }

    private void take(String id, String cookie, int generation) {
        String done = null, note = null;
        Held held = null;
        HttpURLConnection c = null;
        // Android 8 and 9: one file in memory at a time.
        boolean holds = Build.VERSION.SDK_INT < 29 && holding.compareAndSet(false, true);
        try {
            if (Build.VERSION.SDK_INT < 29 && !holds) { note = ONE_AT_A_TIME; throw new IllegalStateException(); }
            if (!host.valid(cookie, generation)) throw new SecurityException();
            c = open(id, cookie);
            if (c.getResponseCode() != 200) throw new IllegalStateException();
            String encoding = c.getContentEncoding();
            if (encoding != null && !"identity".equalsIgnoreCase(encoding)) throw new IllegalStateException();
            long length = c.getContentLengthLong();
            String name = name(c.getHeaderField("Content-Disposition"));
            if (name == null || length < 0 || length > MAX_BYTES) throw new IllegalStateException();
            if (!allowedEnding(name)) { note = refused(name); throw new IllegalStateException(); }
            try (InputStream in = c.getInputStream()) {
                if (Build.VERSION.SDK_INT >= 29) done = intoDownloads(in, length, name, cookie, generation);
                else held = new Held(name, type(name), read(in, length, cookie, generation), cookie, generation);
            }
        } catch (Exception ignored) {
        } finally {
            if (c != null) c.disconnect();
            if (holds && held == null) holding.set(false);
        }
        final String result = done, said = note;
        final Held later = held;
        handler.post(() -> {
            if (later != null) { toChoose.add(later); chooseNext(); }
            else finish(result, false, said);
        });
    }

    private void takeAll(String key, String cookie, int generation) {
        int saved = 0, failed = 0;
        ArrayList<String> said = new ArrayList<>();
        JSONArray files = null;
        HttpURLConnection c = null;
        try {
            if (!host.valid(cookie, generation)) throw new SecurityException();
            c = open("all/" + key, cookie);
            if (c.getResponseCode() != 200) throw new IllegalStateException();
            long length = c.getContentLengthLong();
            if (length < 0 || length > LIST_BYTES) throw new IllegalStateException();
            try (InputStream in = c.getInputStream()) {
                files = new JSONObject(new String(read(in, length, cookie, generation), StandardCharsets.UTF_8)).getJSONArray("files");
            }
            if (files.length() > ALL_FILES) throw new IllegalStateException();
        } catch (Exception ignored) {
            files = null;
        } finally {
            if (c != null) c.disconnect();
        }
        if (files == null) {
            handler.post(() -> { savingAll = false; host.message("Die Dateien ließen sich nicht speichern. Bitte noch einmal tippen."); });
            return;
        }
        final int count = files.length();
        if (count > 0) handler.post(() -> host.message(count == 1 ? "MyAI speichert 1 Datei …" : "MyAI speichert " + count + " Dateien …"));
        for (int i = 0; i < count && host.valid(cookie, generation); i++) {
            JSONObject file = files.optJSONObject(i);
            String name = file == null ? null : file.optString("name", null);
            String relative = file == null ? null : relative(file.optJSONArray("folder"));
            if (!part(name) || relative == null) { failed++; continue; }
            if (!allowedInAll(name)) { String note = refused(name); if (!said.contains(note)) said.add(note); continue; }
            HttpURLConnection one = null;
            try {
                one = open("all/" + key + "/" + i, cookie);
                if (one.getResponseCode() != 200) throw new IllegalStateException();
                long length = one.getContentLengthLong();
                if (!name.equals(name(one.getHeaderField("Content-Disposition"))) || length < 0 || length > MAX_BYTES)
                    throw new IllegalStateException();
                try (InputStream in = one.getInputStream()) { intoDocuments(in, length, relative, name, cookie, generation); }
                saved++;
            } catch (Exception e) {
                failed++;
            } finally {
                if (one != null) one.disconnect();
            }
        }
        final String text = allMessage(saved, failed > 0, said);
        handler.post(() -> { savingAll = false; if (text != null) host.message(text); });
    }

    // Documents/MyAI/…: MyAI's own copy of the same name is replaced (a second „Alle Dateien speichern“) – the new one
    // is written whole first, as a pending item, and only then takes the old one's place, so a broken transfer never
    // leaves a cut file under the real name. A file of another app under that name stays, Android adds „ (1)“.
    private void intoDocuments(InputStream in, long length, String relative, String name, String cookie, int generation) throws Exception {
        ContentResolver resolver = activity.getContentResolver();
        Uri collection = MediaStore.Files.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY);
        Uri old = null;
        try (Cursor row = resolver.query(collection, new String[] {MediaStore.MediaColumns._ID},
                MediaStore.MediaColumns.RELATIVE_PATH + "=? AND " + MediaStore.MediaColumns.DISPLAY_NAME + "=?",
                new String[] {relative, name}, null)) {
            if (row != null && row.moveToFirst()) old = android.content.ContentUris.withAppendedId(collection, row.getLong(0));
        }
        ContentValues values = new ContentValues();
        values.put(MediaStore.MediaColumns.DISPLAY_NAME, name);
        values.put(MediaStore.MediaColumns.MIME_TYPE, type(name));
        values.put(MediaStore.MediaColumns.RELATIVE_PATH, relative);
        values.put(MediaStore.MediaColumns.IS_PENDING, 1);
        Uri item = resolver.insert(collection, values);
        if (item == null) throw new IllegalStateException();
        boolean kept = false;
        try {
            try (OutputStream out = resolver.openOutputStream(item, "w")) {
                if (out == null) throw new IllegalStateException();
                copy(in, out, length, cookie, generation);
            }
            if (!host.valid(cookie, generation)) throw new IllegalStateException();
            values.clear();
            if (old != null) {
                if (resolver.delete(old, null, null) != 1) throw new IllegalStateException();
                values.put(MediaStore.MediaColumns.DISPLAY_NAME, name);  // the place of the old one, by its name
            }
            values.put(MediaStore.MediaColumns.IS_PENDING, 0);
            if (resolver.update(item, values, null, null) != 1) throw new IllegalStateException();
            kept = true;
        } finally {
            if (!kept) {
                try { resolver.delete(item, null, null); } catch (Exception ignored) { }
            }
        }
    }

    static String allMessage(int saved, boolean failed, List<String> notes) {
        String text;
        if (saved == 0) text = failed ? "Die Dateien ließen sich nicht speichern." : notes.isEmpty() ? "Hier sind noch keine Dateien." : null;
        else {
            text = (saved == 1 ? "1 Datei liegt" : saved + " Dateien liegen") + " jetzt in Documents/MyAI.";
            if (failed) text += " Nicht alle Dateien ließen sich speichern.";
        }
        for (String note : notes) text = text == null ? note : text + " " + note;
        return text;
    }

    static String refused(String name) {
        return "„" + name + "“ lädt MyAI am Handy nicht herunter.";
    }

    private byte[] read(InputStream in, long length, String cookie, int generation) throws Exception {
        ByteArrayOutputStream out = new ByteArrayOutputStream((int) length);
        copy(in, out, length, cookie, generation);
        return out.toByteArray();
    }

    private void copy(InputStream in, OutputStream out, long length, String cookie, int generation) throws Exception {
        byte[] buffer = new byte[65536];
        long at = 0;
        int count;
        while ((count = in.read(buffer)) != -1) {
            at += count;
            if (at > length || !host.valid(cookie, generation)) throw new IllegalStateException();
            out.write(buffer, 0, count);
        }
        if (at != length) throw new IllegalStateException();
    }

    // Android 10 and newer: straight into „Downloads“; Android adds „ (1)“ if the name is taken.
    private String intoDownloads(InputStream in, long length, String name, String cookie, int generation) throws Exception {
        ContentResolver resolver = activity.getContentResolver();
        ContentValues values = new ContentValues();
        values.put(MediaStore.MediaColumns.DISPLAY_NAME, name);
        values.put(MediaStore.MediaColumns.MIME_TYPE, type(name));
        values.put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS);
        values.put(MediaStore.MediaColumns.IS_PENDING, 1);
        Uri item = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
        if (item == null) throw new IllegalStateException();
        boolean kept = false;
        try {
            try (OutputStream out = resolver.openOutputStream(item, "w")) {
                if (out == null) throw new IllegalStateException();
                copy(in, out, length, cookie, generation);
            }
            values.clear();
            values.put(MediaStore.MediaColumns.IS_PENDING, 0);
            if (!host.valid(cookie, generation) || resolver.update(item, values, null, null) != 1)
                throw new IllegalStateException();
            kept = true;
        } finally {
            if (!kept) {
                try { resolver.delete(item, null, null); } catch (Exception ignored) { }
            }
        }
        try (Cursor row = resolver.query(item, new String[] {MediaStore.MediaColumns.DISPLAY_NAME}, null, null, null)) {
            if (row != null && row.moveToFirst() && row.getString(0) != null) return row.getString(0);
        } catch (Exception ignored) { }
        return name;
    }

    // Android 8 and 9: the system's „Speichern unter“ (no storage permission), one file after the other.
    private void chooseNext() {
        if (choosing != null || toChoose.isEmpty()) return;
        Held next = toChoose.poll();
        if (!host.valid(next.cookie, next.generation)) { holding.set(false); finish(null, false, null); chooseNext(); return; }
        choosing = next;
        Intent save = new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                .setType(next.type).putExtra(Intent.EXTRA_TITLE, next.name);
        try { activity.startActivityForResult(save, SAVE_REQUEST); }
        catch (ActivityNotFoundException e) { choosing = null; holding.set(false); finish(null, false, null); chooseNext(); }
    }

    /** UI thread: the answer of „Speichern unter“. */
    void chosen(int result, Intent intent) {
        Held file = choosing;
        choosing = null;
        if (file == null) {
            // Android rebuilt the app while „Speichern unter“ was open: the file is gone, say so.
            if (result == Activity.RESULT_OK) host.message("Die Datei ließ sich nicht speichern. Bitte noch einmal herunterladen.");
            return;
        }
        Uri target = intent == null ? null : intent.getData();
        if (result != Activity.RESULT_OK || target == null || !"content".equals(target.getScheme())
                || !host.valid(file.cookie, file.generation)) {
            // Cancelled: nothing is said about this file.
            holding.set(false);
            finish(null, result != Activity.RESULT_OK, null);
            chooseNext();
            return;
        }
        worker.execute(() -> {
            boolean done = false;
            try {
                try (OutputStream out = activity.getContentResolver().openOutputStream(target, "wt")) {
                    if (out == null) throw new IllegalStateException();
                    copy(new ByteArrayInputStream(file.data), out, file.data.length, file.cookie, file.generation);
                }
                done = host.valid(file.cookie, file.generation);
            } catch (Exception ignored) { }
            final boolean written = done;
            holding.set(false);
            handler.post(() -> { chosen = true; finish(written ? file.name : null, false, null); chooseNext(); });
        });
    }

    private void finish(String name, boolean cancelled, String note) {
        if (waiting > 0) waiting--;
        if (name != null) saved.add(name);
        else if (note != null) { if (!notes.contains(note)) notes.add(note); }
        else if (!cancelled) failed = true;
        if (waiting > 0 || choosing != null || !toChoose.isEmpty()) return;
        String text = message(saved, failed, chosen, notes);
        saved.clear(); notes.clear(); failed = false; chosen = false;
        if (text != null) host.message(text);
    }

    // The same words as on the PC (myaiDownload.js savedText); then what was refused, and why.
    static String message(List<String> saved, boolean failed, boolean chosen, List<String> notes) {
        String text;
        if (saved.isEmpty()) text = failed ? "Die Datei ließ sich nicht herunterladen." : null;
        else {
            String where = chosen ? (saved.size() == 1 ? "„" + saved.get(0) + "“ ist gespeichert." : saved.size() + " Dateien sind gespeichert.")
                    : saved.size() == 1 ? "„" + saved.get(0) + "“ liegt in deinem Download-Ordner."
                    : saved.size() + " Dateien liegen in deinem Download-Ordner.";
            text = failed ? where + " Nicht alle Dateien ließen sich herunterladen." : where;
        }
        for (String note : notes) text = text == null ? note : text + " " + note;
        return text;
    }
}
